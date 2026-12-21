import sys
import psycopg2
import dbf

# Carga los datos de una BD de facturaplus con DBASE en una BD postgres.
# Usage: migrate.py ruta_carpeta_ficheros datos_conexion_postgres [--borrar-documentos]
# * ruta_carpeta_ficheros. Carpeta que contiene los ficheros a extraer la información.
# * datos-conexion_postgres. Datos de conexión separado por comas. usuario, password, dbname, hostname, puerto (hostname y puerto opcionales)
# * --borrar-documentos (-b). Vacía también las tablas de documentos antes de
#   cargar. Sin esta opción los documentos se acumulan entre ejecuciones y solo
#   se rehacen los que vengan repetidos en el fichero que se está migrando.
# * --verbose (-v). Imprime cada sentencia SQL. Va bastante más lento, así que
#   solo para depurar.
# Ejemplo:
# python3 migrate.py /home/aulla/tmp2/facturaplus/Copias/copiaFactu/GES2012_/DBF19 USER,PASS,DBNAME
#
# Cada ejercicio de facturaplus es una carpeta distinta (DBF01, DBF02...) y hay
# que lanzar la migración una vez por carpeta. Los maestros (clientes,
# artículos, precios, agentes...) y las existencias se recargan en cada
# ejecución, así que las carpetas se migran SIEMPRE DE LA MAS ANTIGUA A LA MAS
# RECIENTE para que el estado final sea el del último ejercicio.


class Migrator:

    _cursor = None
    _conn = None
    _codcuenta = 0
    # Equivalencia de los codigos de pais de facturaplus con los ISO de eneboo
    PAISES = {
        "ESPA": "ES",
        "PORT": "PT",
        "ALEM": "DE",
        "FRAN": "FR",
        "BR": "BR",
        "PA": "AD",
        "GBR": "GB",
        "EURO": "HU",
        "KAZJ": "KZ",
        "1016": "FR",
    }
    # Codigos de pais de facturaplus que sabe convertir resolve_data
    CODIGOS_PAIS = list(PAISES.keys())
    # Paises de la U.E. entre los que aparecen en la conversion de codpais
    PAISES_UE = ["PT", "FR", "DE", "HU"]
    # Los ejercicios anteriores a 2002 vienen en pesetas y esa divisa no
    # existe en eneboo
    PESETAS = "PTS"
    PESETAS_POR_EURO = 166.386
    # Equivalencia de almacenes de facturaplus con los de eneboo
    ALMACENES = {"AL1": "ALG"}
    # Facturaplus numera las provincias con el codigo del INE y eneboo por
    # orden alfabetico, asi que se casan por nombre. Estos son los nombres
    # que no coinciden literalmente.
    EQUIVALENCIAS_PROVINCIA = {
        "LOGROÑO": "LA RIOJA",
        "OVIEDO": "ASTURIAS",
        "SANTANDER": "CANTABRIA",
        "GRAN CANARIA": "LAS PALMAS",
        "STA CRUZ DE TENERIFE": "SANTA CRUZ DE TENERIFE",
        "A CORUÑA": "LA CORUÑA",
        "GIRONA": "GERONA",
        "LLEIDA": "LERIDA",
        "BIZKAIA": "VIZCAYA",
        "GIPUZKOA": "GUIPUZCOA",
        "ARABA": "ALAVA",
        "ILLES BALEARS": "BALEARES",
    }

    def __init__(self, folder, config_sql, borrar_documentos=False,
                 verbose=False):
        self.folder = folder
        self.config_sql = config_sql
        # Sin esto las tablas de documentos no se vacian: se acumulan los
        # ejercicios que se vayan migrando
        self.borrar_documentos = borrar_documentos
        # Con verbose se imprime cada sentencia, que va mucho mas lento
        self.verbose = verbose
        # Recuento por entidad para el resumen final
        self._resumen = []
        self._omitidos_filtro = {}
        # Cachés de consultas a postgres para los campos calculados
        self._cache_ejercicios = {}
        self._cache_impuestos = {}
        self._cache_dirclientes = {}
        self._cache_facturas = {}
        self._cache_facturas_prov = {}
        self._cache_articulos = {}
        self._cache_impuestos_articulo = {}
        self._cache_almacenes = {}
        self._cache_provincias = {}
        self._cache_albaranes = {}
        self._cache_albaranes_numero = {}
        self._cache_albaranes_prov = {}
        self._cache_pedidos_prov = {}
        self._cache_lineas_pedido = {}
        self._cache_recibos = {}
        self._cache_recibos_prov = {}
        self._cache_divisas = {}
        self._cache_series = {}
        self._cache_cuentas_banco = {}
        self._cache_agencias = {}
        self._cache_divisa_empresa = None
        self._provincias_origen = None
        self._cache_empresa = None
        # Ultimo albaran visto en cada factura, para las facturas agrupadas
        self._ultimo_albaran_factura = {}
        self._ultimo_albaran_factura_prov = {}

        self.migrate()

    def migrate(self):
        schemas = self.get_migrations_schemas()

        # Primera pasada: entidades sin "key", que se cargan borrando e insertando.
        for entity in self.get_migrations_entities():
            if "key" in schemas[entity]:
                continue
            schema = schemas[entity]
            table = schema.get("table", entity)
            print("MIGRANDO", entity)
            self.execute_sqls(entity, schema.get("pre_sql", []))
            datas = self.resolve_datas_entity(entity)
            # Los documentos solo se borran si se ha pedido al lanzar: si no,
            # se acumulan los ejercicios ya migrados
            if not schema.get("documental") or self.borrar_documentos:
                self.cursor().execute("DELETE FROM " + table)
            if entity in ["cuentasbcocli", "cuentasbcoprov"]:
                self._codcuenta = 0
            reemplazados = 0
            for data in datas:
                if entity in ["cuentasbcocli", "cuentasbcoprov"]:
                    self._codcuenta += 1
                    data["codcuenta"] = self.ceros_izquierda(
                        6, self._codcuenta)
                if self.reemplaza_documento(table, schema, data):
                    reemplazados += 1
                self.insert_data_into_entity(table, data)
                self.reasigna_referencias(table, schema)
            self._resumen.append((entity, len(datas), reemplazados))
            self.execute_post_sql(entity, schemas[entity])
            # Una sola confirmacion por entidad: fila a fila iba muy lento
            self.connection().commit()
            print("   %s filas" % (len(datas)))

        # Segunda pasada: entidades con "key", que actualizan filas ya insertadas.
        # Va aparte para que los updates vean siempre todos los inserts hechos,
        # independientemente del orden de declaracion del esquema.
        for entity in self.get_migrations_entities():
            if not "key" in schemas[entity]:
                continue
            table = schemas[entity].get("table", entity)
            print("ACTUALIZANDO", entity)
            datas = self.resolve_datas_entity(entity)
            for data in datas:
                self.update_data_into_entity(
                    table, data, schemas[entity]["key"])
            self.execute_post_sql(entity, schemas[entity])
            self.connection().commit()
            print("   %s filas" % (len(datas)))

        print()
        print("RESUMEN")
        for entity, insertadas, reemplazadas in self._resumen:
            detalle = ""
            if reemplazadas:
                detalle += ", %s ya estaban y se han rehecho" % (reemplazadas)
            omitidas = self._omitidos_filtro.get(entity, 0)
            if omitidas:
                detalle += ", %s descartadas del fichero" % (omitidas)
            print("  %-28s %5s filas%s" % (entity, insertadas, detalle))
        print("MIGRACION FINALIZADA")

    def reemplaza_documento(self, table, schema, data):
        """Si el documento ya esta migrado lo borra con todo lo que cuelga de
        el, para que se quede la version del fichero que se esta migrando.
        Devuelve si habia que reemplazarlo."""
        reemplazo = schema.get("reemplazo")
        if not reemplazo:
            return False

        clave = reemplazo["clave"]
        valor = data.get(clave)
        if valor is None or valor == "":
            return False

        cursor = self.cursor()
        cursor.execute("SELECT %s FROM %s WHERE %s = '%s'"
                       % (reemplazo["id"], table, clave, str(valor).replace("'", "''")))
        row = cursor.fetchone()
        if row is None:
            return False
        idviejo = row[0]

        for sql in reemplazo.get("borrar_hijas", []):
            cursor.execute(sql % {"id": idviejo})
        cursor.execute("DELETE FROM %s WHERE %s = %s"
                       % (table, reemplazo["id"], idviejo))

        # El id cacheado de ese documento ya no vale
        cache = getattr(self, reemplazo["cache"], None) if reemplazo.get(
            "cache") else None
        if cache is not None:
            cache.pop(valor, None)
        # Estas van por numero o por posicion, asi que se vacian enteras
        self._cache_albaranes_numero = {}
        self._cache_lineas_pedido = {}

        # Y lo que le apuntaba desde otros ejercicios hay que repuntarlo al id
        # nuevo, que solo se conoce despues de insertar
        self._reasignar_pendiente = (reemplazo, valor, idviejo) \
            if reemplazo.get("reasignar") else None
        return True

    def reasigna_referencias(self, table, schema):
        """Repunta al id nuevo lo que apuntaba al documento reemplazado."""
        pendiente = getattr(self, "_reasignar_pendiente", None)
        if not pendiente:
            return
        reemplazo, valor, idviejo = pendiente
        self._reasignar_pendiente = None

        cursor = self.cursor()
        cursor.execute("SELECT %s FROM %s WHERE %s = '%s'"
                       % (reemplazo["id"], table, reemplazo["clave"],
                          str(valor).replace("'", "''")))
        row = cursor.fetchone()
        if row is None:
            return
        for sql in reemplazo["reasignar"]:
            cursor.execute(sql % {"nuevo": row[0], "viejo": idviejo})

    def execute_post_sql(self, entity, schema):
        # Sentencias que deben ejecutarse cuando la entidad ya esta cargada
        # (ajuste de secuencias, recalculos, etc.)
        self.execute_sqls(entity, schema.get("post_sql", []))

    def execute_sqls(self, entity, sqls):
        for sql in sqls:
            if self.verbose:
                print("SQL", entity)
                print(sql)
            self.cursor().execute(sql)

    def sql_value(self, value):
        # Los campos vacios de los dbf llegan como None y deben grabarse como
        # NULL, no como la cadena 'None' (rompe en columnas numericas o fecha)
        if value is None:
            return "NULL"
        return "'%s'" % (str(value).replace("'", "''"))

    def insert_data_into_entity(self, table, data):
        # obtenemos el schema de la entidad
        sql_fields = ""
        sql_values = ""

        for field, value in data.items():
            # print("%s = %s" % (field, value))
            sql_fields += field + ", "
            sql_values += self.sql_value(value) + ", "

        # reemplazar los ' en las cadenas values

        sql_insert = "INSERT INTO " + table + \
            " (" + sql_fields[:-2] + ") VALUES (" + sql_values[:-2] + ")"
        if self.verbose:
            print(sql_insert)
        # El commit se hace al terminar la entidad, no fila a fila
        self.cursor().execute(sql_insert)

    def update_data_into_entity(self, table, data, key_fields):
        # Los campos de key_fields forman el WHERE, el resto el SET.
        sql_set = ""
        sql_where = ""

        for field in key_fields:
            value = data.get(field)
            # Sin clave no podemos localizar la fila, nos saltamos el registro
            if value is None or value == "":
                return
            value = str(value).replace("'", "''")
            sql_where += field + " = '%s' AND " % (value)

        for field, value in data.items():
            if field in key_fields:
                continue
            sql_set += field + " = %s, " % (self.sql_value(value))

        # Si solo vienen los campos clave no hay nada que actualizar
        if sql_set == "":
            return

        sql_update = "UPDATE " + table + " SET " + \
            sql_set[:-2] + " WHERE " + sql_where[:-5]
        if self.verbose:
            print(sql_update)
        self.cursor().execute(sql_update)

    def resolve_datas_entity(self, entity):
        schema = self.get_migrations_schemas()[entity]
        # obtenemos el fichero de la entidad
        file = schema["file"]
        # obtenemos los campos de la entidad
        fields = schema["fields"]
        # ficheros dbf relacionados, indexados en memoria
        lookups = schema.get("lookups", {})
        indexes = self.resolve_indexes(lookups)
        # filtro opcional de registros, resuelto en el metodo filtro_<nombre>
        filtro = schema.get("filtro")
        # campos de enlace que no pueden quedar sin resolver
        obligatorios = schema.get("obligatorios", [])
        # un registro del dbf puede dar varias filas destino (p.ej. los plazos
        # de una forma de pago), que resuelve el metodo expande_<nombre>
        expansion = schema.get("expansion")
        # obtenemos los datos del fichero
        datas = []
        table = dbf.Table(self.folder + "/" + file, codepage="cp1252")
        table.open()
        for record in table:
            # Los dbf conservan los registros borrados marcados
            if dbf.is_deleted(record):
                continue
            related = self.resolve_related(record, lookups, indexes)
            if filtro and not getattr(self, "filtro_" + filtro)(record, related):
                self._omitidos_filtro[entity] = self._omitidos_filtro.get(
                    entity, 0) + 1
                continue
            data = {}
            for field, value in fields.items():
                # print("%s = %s" % (field, value))
                if len(value) == 1:
                    data[field] = value[0]
                elif value[0].startswith("@"):
                    # Campo calculado, se resuelve en el metodo calc_<nombre>
                    data[field] = getattr(self, "calc_" + value[0][1:])(
                        record, related)
                else:
                    # if field == "contacto":
                    #    print(field, value, record[value[0]])
                    data[field] = self.format_data(self.raw_value(record, related, value[0]
                                                                  ), field, value[1], value[2] if len(value) == 3 else None, record)

            # Si no se ha podido resolver un enlace obligatorio la fila se
            # descarta: en los ficheros antiguos hay hijos sin su documento
            if any(data.get(campo) is None for campo in obligatorios):
                self._omitidos_filtro[entity] = self._omitidos_filtro.get(
                    entity, 0) + 1
                continue

            if expansion:
                datas.extend(getattr(self, "expande_" + expansion)(
                    record, related, data))
            else:
                datas.append(data)
        table.close()
        return datas

    def raw_value(self, record, related, source):
        # El origen puede ser un campo del propio fichero (CCODCLI) o de un
        # fichero relacionado declarado en "lookups" (dir.CDIRCLI)
        if "." in source:
            alias, field = source.split(".", 1)
            related_record = related.get(alias)
            value = related_record.get(field) if related_record else None
        else:
            # No vale mirar antes en field_names: en los ficheros de los
            # ejercicios antiguos (Transpor, Almacen) la lista sale vacia
            # aunque el campo se lea bien por su nombre
            try:
                value = record[source]
            except Exception:
                value = None

        return self.texto_valor(value)

    def texto_valor(self, value):
        if value is None:
            return None
        # Esos mismos ficheros devuelven los campos sin descodificar
        if isinstance(value, bytes):
            value = value.decode("cp1252", "replace")
        # Algun fichero antiguo trae bytes nulos en los campos de texto y
        # postgres no los admite
        return str(value).replace("\x00", "").strip()

    def resolve_indexes(self, lookups):
        # Carga en memoria los ficheros relacionados, indexados por su clave
        indexes = {}
        for alias, config in lookups.items():
            index = {}
            table = dbf.Table(
                self.folder + "/" + config["file"], codepage="cp1252")
            table.open()
            for record in table:
                if dbf.is_deleted(record):
                    continue
                key = self.lookup_key(
                    [record[field] for field in config["key"]], config)
                if key not in index:
                    index[key] = {field: record[field]
                                  for field in table.field_names}
            table.close()
            indexes[alias] = index
        return indexes

    def resolve_related(self, record, lookups, indexes):
        # Localiza, para el registro actual, su registro en cada fichero
        # relacionado. Los campos de "on" pueden venir de un lookup anterior
        # (p.ej. "fac.CIDENDIR" en los recibos, que no llevan direccion)
        related = {}
        for alias, config in lookups.items():
            values = {field: self.raw_value(record, related, field)
                      for field in config["on"]}
            related_record = indexes[alias].get(
                self.lookup_key(values.values(), config))
            if related_record is None and config.get("fallback"):
                values.update(config["fallback"])
                related_record = indexes[alias].get(
                    self.lookup_key(values.values(), config))
            related[alias] = related_record
        return related

    def lookup_key(self, values, config):
        key = []
        for value in values:
            value = "" if value is None else str(value).strip()
            if config.get("normaliza"):
                # En unos ficheros el identificador viene como '1' y en otros
                # como '01' o '00'
                value = value.lstrip("0") or "0"
            key.append(value)
        return tuple(key)

    def resolve_data(self, data, name, record):

        if name == "codsubcuenta":
            data = self.normaliza_codsubcuenta(data)
        elif name == "idprovincia":
            # El codigo de facturaplus no sirve como id en eneboo
            data = self.provincia_de_codigo(data)[0]
        elif name == "provincia":
            data = self.provincia_de_codigo(data)[1]
        elif name == "codpais":
            data = self.codigo_pais(data)
        elif name == "domfacturacion":
            data = data == '0'
        elif name == "domenvio":
            data = data != '0'
        elif name == "ctadc":
            if not data:
                data = self.resolve_cuenta(record)
            # iban = data[:4]
            # entidad = data[4:8]
            # oficina = data[8:12]
            dc = data[12:14]
            # cuenta = data[14:]
            data = dc
        elif name == "codigocuenta":
            data = data[4:]
        return data

    def normaliza_codsubcuenta(self, codigo, longitud=10):
        """Pasa el codigo de subcuenta de facturaplus al de eneboo, que las
        lleva de 10 digitos (ejercicios.longsubcuenta). Los ceros se meten
        DETRAS del codigo de cuenta, que son los 3 primeros digitos:
        430002469 -> 4300002469, 5720001 -> 5720000001. No vale buscar el
        primer "0" del codigo, porque en cuentas tipo 102 o 407 los ceros se
        colarian dentro de la propia cuenta."""
        codigo = str(codigo or "").strip()
        if not codigo:
            return codigo
        if len(codigo) > longitud:
            raise Exception("Subcuenta de mas de %s digitos: %s"
                            % (longitud, codigo))
        return codigo[:3] + "0" * (longitud - len(codigo)) + codigo[3:]

    def codigo_pais(self, codigo):
        # Los codigos de facturaplus son de cosecha propia ('ESPA', 'KAZJ') y
        # los que no estan en la tabla se quedan en España
        codigo = str(codigo or "").strip()
        if not codigo:
            return "ES"
        if codigo in self.PAISES:
            return self.PAISES[codigo]
        print("No se ha encontrado codpais: " + codigo + ". Sustituido por ES")
        return "ES"

    def resolve_cuenta(self, record):
        # print(record)
        entidad = record["CENTIDAD"]
        agencia = record["CAGENCIA"]
        codigo = record["CCUENTA"]
        # resolver dc de entidad + agencia
        ccc = self.calcular_dc_ccc(entidad, agencia, codigo)
        return ccc

    def construir_ccc(self, entidad: str, oficina: str, cuenta: str) -> str:
        dc = self.calcular_dc_ccc(entidad, oficina, cuenta)
        return f"{str(entidad).zfill(4)}{str(oficina).zfill(4)}{dc}{str(cuenta).zfill(10)}"

    def calcular_dc_ccc(self, entidad: str, oficina: str, cuenta: str) -> str:
        entidad = str(entidad).zfill(4)
        oficina = str(oficina).zfill(4)
        cuenta = str(cuenta).zfill(10)
        print("CCC:", entidad, oficina, cuenta)
        if not (entidad.isdigit() and oficina.isdigit() and cuenta.isdigit()):
            raise ValueError("Entidad, oficina y cuenta deben ser numéricos.")
        if len(entidad) != 4 or len(oficina) != 4 or len(cuenta) != 10:
            raise ValueError(
                "Longitudes esperadas: entidad=4, oficina=4, cuenta=10.")

        dc1 = self._dc_parcial("00" + entidad + oficina)
        dc2 = self._dc_parcial(cuenta)
        return f"{dc1}{dc2}"

    def _dc_parcial(self, numero_10_digitos: str) -> int:
        pesos = [1, 2, 4, 8, 5, 10, 9, 7, 3, 6]
        s = sum(int(d) * p for d, p in zip(numero_10_digitos, pesos))
        r = s % 11
        dc = 11 - r
        if dc == 10:
            return 1
        if dc == 11:
            return 0
        return dc

    # -- Campos calculados comunes a albaranes y facturas -----------------

    def valor_campo(self, record, campo):
        # Los calculos se comparten entre ficheros que no tienen exactamente
        # los mismos campos
        try:
            valor = record[campo]
        except Exception:
            return ""
        return self.texto_valor(valor) or ""

    def calc_hora(self, record, related):
        timestamp = self.valor_campo(record, "CTIMESTAMP")
        return timestamp[11:19] if len(timestamp) >= 19 else "00:00:00"

    def calc_fecha_alta(self, record, related):
        timestamp = self.valor_campo(record, "CTIMESTAMP")
        return timestamp[:10] if len(timestamp) >= 10 else None

    def calc_codalmacen(self, record, related):
        codalmacen = self.valor_campo(record, "CCODALM")
        return self.ALMACENES.get(codalmacen, codalmacen)

    def calc_codpais(self, record, related):
        return self.resolve_data(self.pais_origen(record, related), "codpais", record)

    def pais_origen(self, record, related):
        # El pais del propio documento manda; si viene vacio o con basura se
        # usa el de la direccion de envio y por ultimo el del cliente
        # En los ficheros de proveedores el campo se llama CNACPRO
        valores = [self.valor_campo(record, campo)
                   for campo in ["CNACCLI", "CNACPRO"]]
        for alias in ["dir", "cli", "pro"]:
            registro = related.get(alias)
            if not registro:
                continue
            valores.append(self.valor_campo(registro, "CNACCLI"))
            valores.append(self.valor_campo(registro, "CNACPRO"))
        for valor in valores:
            if valor in self.CODIGOS_PAIS:
                return valor
        return ""

    def calc_regimeniva(self, record, related):
        # Los documentos exentos (serie B, clientes intracomunitarios) llevan
        # el desglose de bases al 0% aunque las lineas tengan el iva del
        # articulo
        if not self.documento_exento(related):
            return "General"

        codpais = self.calc_codpais(record, related)
        if codpais == "ES":
            return "Exento"
        if codpais in self.PAISES_UE:
            return "U.E."
        return "Exportaciones"

    def calc_codgrupoivaneg(self, record, related):
        codpais = self.calc_codpais(record, related)
        if codpais in self.PAISES_UE:
            return "CUE"
        # Fuera de la U.E. las operaciones son exportaciones
        return "NACIONAL" if codpais == "ES" else "EXPORT"

    def pais_ue(self, record, related):
        return self.calc_codpais(record, related) in self.PAISES_UE

    def documento_exento(self, related):
        base = related.get("base")
        if base is None:
            return False
        return not float(base["NIVA"] or 0)

    def cabecera_documento(self, record, related):
        # Para las lineas, la cabecera del albaran o de la factura
        return related.get("alb") or related.get("fac") or record

    def dpp_documento(self, related):
        # Descuento por pronto pago de la cabecera: en Eneboo no hay descuento
        # global en el documento, se reparte como importe en las lineas
        # Los documentos de compra no tienen ese campo
        cabecera = related.get("alb") or related.get("fac")
        return float(self.valor_campo(cabecera, "NDPP") or 0) if cabecera else 0.0

    def calc_dtolineal_linea(self, record, related):
        dtolineal = float(record["NDTOLIN"] or 0)
        dpp = self.dpp_documento(related)
        if not dpp:
            return dtolineal
        return round(dtolineal + float(record["NTOTLINEA"]) * dpp / 100, 2)

    def calc_pvptotal_linea(self, record, related):
        total = float(record["NTOTLINEA"])
        dpp = self.dpp_documento(related)
        if not dpp:
            return total
        return round(total - round(total * dpp / 100, 2), 2)

    def calc_iva_linea(self, record, related):
        if self.documento_exento(related):
            return 0.0
        return float(record["NIVA"] or 0)

    # Las lineas separadoras de las facturas agrupadas traen los importes
    # vacios y estas columnas no admiten nulos
    def calc_cantidad_linea(self, record, related):
        return float(record["NCANENT"] or 0)

    def calc_pvpunitario_linea(self, record, related):
        return float(record["NPREUNIT"] or 0)

    def calc_pvpsindto_linea(self, record, related):
        return float(record["NTOTBRUTO"] or 0)

    def calc_dtopor_linea(self, record, related):
        return float(record["NDTO"] or 0)

    def calc_codimpuesto(self, record, related):
        return self.impuesto_de_iva(self.calc_iva_linea(record, related))

    def calc_recargo_linea(self, record, related):
        base = related.get("base")
        return float(base["NREC"]) if base and base["NREC"] is not None else None

    def calc_observaciones(self, record, related):
        # Ni albaranescli ni facturascli tienen hueco para los datos de
        # expedicion, se vuelcan etiquetados en observaciones
        partes = []
        for etiqueta, campo in [("", "COBSERV"),
                                ("Su pedido", "CSUPED"),
                                ("Condiciones entrega", "CCONDENT"),
                                ("Expedicion", "CEXPED"),
                                ("Portes", "CTPORTES"),
                                ("Seguimiento", "CTRACKING"),
                                ("Transporte", "CCODTRAN"),
                                ("Causa rectificacion", "CCAUSAREC")]:
            valor = self.valor_campo(record, campo)
            if not valor:
                continue
            # El transportista tiene su propio campo: aqui solo se deja el
            # texto de los codigos que no esten en el maestro de agencias
            if campo == "CCODTRAN" and self.existe_agencia(valor):
                continue
            partes.append("%s: %s" % (etiqueta, valor) if etiqueta else valor)

        bultos = self.valor_campo(record, "NBULTOS")
        if bultos and float(bultos):
            partes.append("Bultos: %s" % (int(float(bultos))))

        return "\n".join(partes)

    def calc_coddir(self, record, related):
        direccion = related.get("dir")
        if not direccion:
            return None
        return self.id_direccion(str(record["CCODCLI"]).strip(),
                                 str(direccion["CDIRCLI"]).strip()[:100])

    def calc_referencia_linea(self, record, related):
        # Las lineas de texto libre no llevan articulo, y en las facturas
        # agrupadas la referencia lleva el texto "Albaran Nº ..."
        referencia = str(record["CREF"]).strip()[:18]
        if not referencia or not self.existe_articulo(referencia):
            return None
        return referencia

    def calc_descripcion_linea(self, record, related):
        # Si no hay detalle (lineas separadoras de albaran) se usa el texto
        # que viene en la referencia
        return (str(record["CDETALLE"]).strip() or str(record["CREF"]).strip())[:100]

    # -- Campos calculados de albaranes -----------------------------------

    def calc_ejercicio(self, record, related):
        cabecera = related.get("alb") or record
        return self.ejercicio_de_fecha(str(cabecera["DFECALB"]).strip())

    def calc_codigo_albaran(self, record, related):
        # Mismo formato que construirCodigo de flfacturac.qs:
        # ejercicio(4) + serie(2) + numero(6). En las lineas la serie y la
        # fecha salen de la cabecera, que esta en el lookup
        cabecera = related.get("alb") or record
        return self.ceros_izquierda(4, self.ejercicio_de_fecha(str(cabecera["DFECALB"]).strip())) \
            + self.ceros_izquierda(2, str(cabecera["CSERIE"]).strip()) \
            + self.ceros_izquierda(6, str(record["NNUMALB"]).strip())

    def calc_ptefactura(self, record, related):
        return not record["LFACTURADO"]

    def calc_idfactura_albaran(self, record, related):
        # CFACTURA viene como 'A    14617' (serie + numero)
        factura = str(record["CFACTURA"]).strip()
        numero = factura[1:].strip()
        if not factura or not numero.isdigit():
            return 0
        codigo = self.codigo_factura(
            str(record["DFECALB"]).strip(), factura[0], numero)
        return self.id_factura(codigo) or 0

    # -- Campos calculados de facturas ------------------------------------

    def codigo_factura(self, fecha, serie, numero):
        return self.ceros_izquierda(4, self.ejercicio_de_fecha(fecha)) \
            + self.ceros_izquierda(2, serie) \
            + self.ceros_izquierda(6, numero)

    def calc_ejercicio_factura(self, record, related):
        cabecera = self.cabecera_documento(record, related)
        return self.ejercicio_de_fecha(str(cabecera["DFECFAC"]).strip())

    def calc_codigo_factura(self, record, related):
        cabecera = self.cabecera_documento(record, related)
        return self.codigo_factura(str(cabecera["DFECFAC"]).strip(),
                                   str(cabecera["CSERIE"]).strip(),
                                   str(cabecera["NNUMFAC"]).strip())

    def calc_idfactura(self, record, related):
        return self.id_factura(self.calc_codigo_factura(record, related))

    def calc_recfinanciero_factura(self, record, related):
        return float(record["NRECFINANC"] or 0)

    def calc_deabono_factura(self, record, related):
        return float(record["NTOTFAC"] or 0) < 0

    def calc_automatica_factura(self, record, related):
        # Tipo 2 (de albaran) y 3 (agrupada de varios albaranes)
        return int(record["NTIPOFAC"] or 0) in [2, 3]

    def calc_idalbaran_linea(self, record, related):
        # Linea de factura: solo trae el numero del albaran (y a veces su
        # fecha), y ese numero se repite entre ejercicios
        datos = self.arrastre_albaran(record, related,
                                      self._ultimo_albaran_factura)
        if not datos:
            return None
        numero, fecha = datos
        ejercicios = []
        if fecha:
            ejercicios.append(self.ejercicio_de_fecha(fecha))
        ejercicio_factura = self.calc_ejercicio_factura(record, related)
        for candidato in [ejercicio_factura, str(int(ejercicio_factura) - 1)]:
            if candidato not in ejercicios:
                ejercicios.append(candidato)
        for ejercicio in ejercicios:
            idalbaran = self.id_albaran_por_numero(numero, ejercicio)
            if idalbaran:
                return idalbaran
        return None

    def calc_idalbaran_linea_albaran(self, record, related):
        # Linea de albaran: la cabecera esta en el lookup
        return self.id_albaran(self.calc_codigo_albaran(record, related))

    def arrastre_albaran(self, record, related, estado):
        # En las facturas agrupadas solo la linea separadora
        # ("Albaran Nº 19560") trae el numero de albaran, el resto de lineas
        # cuelgan de ella. Se arrastra tambien su fecha, que hace falta para
        # saber de que ejercicio es el albaran.
        clave = (str(record["CSERIE"]).strip(), str(record["NNUMFAC"]).strip())
        numero = int(record["NNUMALB"] or 0)
        if numero:
            estado[clave] = (str(numero), self.valor_campo(record, "DFECALB"))
        elif clave in estado:
            return estado[clave]
        else:
            cabecera = related.get("fac")
            numero = int(cabecera["NNUMALB"] or 0) if cabecera else 0
            return (str(numero), "") if numero else None
        return estado[clave]

    def calc_totallinea_iva(self, record, related):
        return round(float(record["NBASE"] or 0)
                     + float(record["NIMPIVA"] or 0)
                     + float(record["NIMPREC"] or 0), 2)

    def calc_idfacturarect(self, record, related):
        codigo = self.codigo_factura_rectificada(record)
        return self.id_factura(codigo) if codigo else None

    def calc_codigorect(self, record, related):
        return self.codigo_factura_rectificada(record)

    def codigo_factura_rectificada(self, record):
        # CNUMFACREC viene como 'A/    15130'
        rectificada = str(record["CNUMFACREC"]).strip()
        if "/" not in rectificada:
            return None
        serie, numero = rectificada.split("/", 1)
        numero = numero.strip()
        if not numero.isdigit():
            return None
        fecha = str(record["DFECFACREC"]).strip()
        if len(fecha) < 10:
            fecha = str(record["DFECFAC"]).strip()
        return self.codigo_factura(fecha, serie.strip(), numero)

    # -- Campos calculados de facturas de proveedor -----------------------
    # Los ficheros de compra usan los mismos nombres de campo que los de
    # venta (CSERIE, NNUMFAC, DFECFAC, NNUMALB...), asi que se reutilizan los
    # calculos de arriba salvo los que consultan a facturascli

    def calc_idfactura_prov(self, record, related):
        return self.id_factura_prov(self.calc_codigo_factura(record, related))

    def calc_nombre_proveedor(self, record, related):
        proveedor = related.get("pro")
        return (self.valor_campo(record, "CNOMPRO")
                or (self.valor_campo(proveedor, "CNOMPRO") if proveedor else ""))[:100]

    def calc_cifnif_proveedor(self, record, related):
        proveedor = related.get("pro")
        return (self.valor_campo(record, "CNIFDNI")
                or (self.valor_campo(proveedor, "CNIFDNI") if proveedor else ""))[:20]

    def calc_idalbaran_linea_prov(self, record, related):
        return self.arrastre_albaran(record, related,
                                     self._ultimo_albaran_factura_prov)

    def calc_idfacturarect_prov(self, record, related):
        codigo = self.codigo_factura_rectificada(record)
        return self.id_factura_prov(codigo) if codigo else None

    def calc_idfactura_albaran_prov(self, record, related):
        # CFACTURA de la cabecera del albaran de compra: serie + numero
        factura = str(record["CFACTURA"]).strip()
        numero = factura[1:].strip()
        if not factura or not numero.isdigit():
            return None
        codigo = self.codigo_factura(
            str(record["DFECALB"]).strip(), factura[0], numero)
        return self.id_factura_prov(codigo)

    # -- Campos calculados de recibos -------------------------------------

    def calc_codigo_recibo(self, record, related):
        return self.calc_codigo_factura(record, related) + "-" \
            + self.ceros_izquierda(2, str(record["CCONTADOR"]).strip() or "1")

    def calc_estado_recibo(self, record, related):
        return "Pagado" if int(record["NESTADO"] or 0) == 2 else "Emitido"

    def calc_idempresa(self, record, related):
        return self.id_empresa()

    # -- Campos calculados de pedidos de compra ---------------------------

    def calc_ejercicio_pedido(self, record, related):
        cabecera = related.get("ped") or record
        return self.ejercicio_de_fecha(str(cabecera["DFECPED"]).strip())

    def calc_codigo_pedido(self, record, related):
        # Facturaplus no serie los pedidos de compra, van todos a la serie A
        return self.ceros_izquierda(4, self.calc_ejercicio_pedido(record, related)) \
            + self.ceros_izquierda(2, "A") \
            + self.ceros_izquierda(6, str(record["NNUMPED"]).strip())

    def calc_fechaentrada_pedido(self, record, related):
        # La columna no admite nulos y facturaplus no guarda la fecha de
        # entrega en estos pedidos
        return self.valor_campo(record, "DFECENT") or str(record["DFECPED"]).strip()

    def calc_servido_pedido(self, record, related):
        return "Sí" if str(record["CESTADO"]).strip() == "R" else "No"

    def calc_editable_pedido(self, record, related):
        # La aplicacion bloquea la edicion en cuanto el pedido esta servido
        return self.calc_servido_pedido(record, related) != "Sí"

    def calc_cantidad_pedida(self, record, related):
        return float(record["NCANPED"] or 0)

    def calc_pvpunitario_compra(self, record, related):
        return float(record["NPREDIV"] or 0)

    def calc_totalenalbaran(self, record, related):
        # Cantidad ya recibida: es lo que mira la aplicacion para saber si el
        # pedido esta servido. Se topa a la cantidad pedida, como hace
        # comprobarCantidadServida de flfacturac.qs
        return min(float(record["NCANENT"] or 0), float(record["NCANPED"] or 0))

    def calc_cerrada_linea(self, record, related):
        cantidad = float(record["NCANPED"] or 0)
        recibida = float(record["NCANENT"] or 0)
        return bool(recibida) and recibida >= cantidad

    def calc_codimpuesto_articulo(self, record, related):
        # Los pedidos de compra de facturaplus no llevan iva, se toma el del
        # articulo
        return self.impuesto_de_articulo(str(record["CREF"]).strip())[0]

    def calc_iva_articulo(self, record, related):
        return self.impuesto_de_articulo(str(record["CREF"]).strip())[1]

    def calc_idpedido_linea_pedido(self, record, related):
        # Linea de pedido de compra: su cabecera esta en el lookup
        return self.id_pedido_prov(self.calc_codigo_pedido(record, related))

    # -- Campos calculados de albaranes de compra -------------------------

    def calc_ejercicio_albaran_prov(self, record, related):
        cabecera = self.cabecera_documento(record, related)
        return self.ejercicio_de_fecha(str(cabecera["DFECALB"]).strip())

    def calc_codigo_albaran_prov(self, record, related):
        cabecera = self.cabecera_documento(record, related)
        return self.ceros_izquierda(4, self.calc_ejercicio_albaran_prov(record, related)) \
            + self.ceros_izquierda(2, str(cabecera["CSERIE"]).strip()) \
            + self.ceros_izquierda(6, str(record["NNUMALB"]).strip())

    def calc_idalbaran_linea_albaran_prov(self, record, related):
        return self.id_albaran_prov(self.calc_codigo_albaran_prov(record, related))

    def pedido_de_linea_albaran(self, record, related):
        # El numero de pedido viene en la linea y, si no, en la cabecera
        numero = int(record["NNUMPED"] or 0)
        if not numero:
            cabecera = related.get("alb")
            numero = int(cabecera["NNUMPED"] or 0) if cabecera else 0
        return numero

    def codigo_pedido_de_linea_albaran(self, record, related):
        numero = self.pedido_de_linea_albaran(record, related)
        if not numero:
            return None
        # La fecha del pedido viene en la linea; si no, se prueba con el
        # ejercicio del propio albaran
        fecha = self.valor_campo(record, "DFECPED")
        if not fecha:
            ejercicio = self.calc_ejercicio_albaran_prov(record, related)
        else:
            ejercicio = self.ejercicio_de_fecha(fecha)
        return self.ceros_izquierda(4, ejercicio) + "0A" \
            + self.ceros_izquierda(6, str(numero))

    def calc_idpedido_linea(self, record, related):
        codigo = self.codigo_pedido_de_linea_albaran(record, related)
        return self.id_pedido_prov(codigo) if codigo else None

    def calc_idlineapedido_linea(self, record, related):
        # NLINEA de la linea de albaran es el numero de linea DEL PEDIDO
        idpedido = self.calc_idpedido_linea(record, related)
        linea = int(record["NLINEA"] or 0)
        if not idpedido or not linea:
            return None
        return self.idlinea_pedido_prov(idpedido, linea,
                                        str(record["CREF"]).strip())

    # -- Agentes comerciales ----------------------------------------------

    def calc_nombreap_agente(self, record, related):
        # Igual que calcula la ficha de agentes: apellidos y nombre
        partes = [str(record[campo]).strip()
                  for campo in ["CAPEAGE", "CNBRAGE"]]
        return " ".join(parte for parte in partes if parte)[:150]

    # -- Precios especiales por cliente ------------------------------------

    def calc_pvp_atipica(self, record, related):
        # Cuando la atipica no fija precio (NMODOP = 3) solo lleva descuento,
        # asi que el precio de partida es el del articulo
        precio = float(record["NPRECIO"] or 0)
        if precio:
            return precio
        articulo = related.get("art")
        return float(self.valor_campo(articulo, "NPVP") or 0) if articulo else 0.0

    # -- Divisa del documento ---------------------------------------------

    def calc_tasaconv_documento(self, record, related):
        # Los documentos en pesetas traen el valor del euro a cero
        cabecera = self.cabecera_documento(record, related)
        tasa = float(self.valor_campo(cabecera, "NVALEURO") or 0)
        if tasa:
            return tasa
        return self.tasa_divisa(self.valor_campo(cabecera, "CCODDIV")) or 1.0

    def total_en_euros(self, record, related, campo):
        total = float(self.valor_campo(record, campo) or 0)
        return round(total * self.calc_tasaconv_documento(record, related), 2)

    def calc_totaleuros_albaran(self, record, related):
        return self.total_en_euros(record, related, "NTOTFAC")

    def calc_totaleuros_factura(self, record, related):
        return self.total_en_euros(record, related, "NTOTFAC")

    def calc_totaleuros_albaran_prov(self, record, related):
        return self.total_en_euros(record, related, "NTOTALB")

    def calc_importeeuros_recibo(self, record, related):
        return self.total_en_euros(record, related, "NIMPORTE")

    # -- Registros de documento sin numero --------------------------------
    # Algun fichero antiguo trae cabeceras y lineas con todo a nulo y el
    # numero de documento a cero

    def filtro_albaran_valido(self, record, related):
        return bool(int(record["NNUMALB"] or 0))

    def filtro_factura_valida(self, record, related):
        return bool(int(record["NNUMFAC"] or 0))

    def filtro_pedido_valido(self, record, related):
        return bool(int(record["NNUMPED"] or 0))

    # -- Compras: articulos por proveedor y cobros ------------------------

    def filtro_proveedor_existe(self, record, related):
        return related.get("pro") is not None

    def calc_coddivisa_compra(self, record, related):
        coddivisa = str(record["CCODDIV"]).strip()
        return self.divisa_valida(coddivisa) or self.divisa_empresa()

    def calc_idrecibo_pago(self, record, related):
        return self.id_recibo(self.calc_codigo_recibo(record, related))

    def calc_idrecibo_pago_prov(self, record, related):
        return self.id_recibo_prov(self.calc_codigo_recibo(record, related))

    def calc_tipo_pagodevol(self, record, related):
        # 1 = pago, 2 = devolucion
        return "Devolución" if int(record["NPAGDEV"] or 0) == 2 else "Pago"

    # -- Stock ------------------------------------------------------------

    def filtro_stock_con_articulo(self, record, related):
        # En Stocks.dbf hay una fila sin referencia y cinco de articulos que
        # ya no existen, todas con stock cero
        referencia = str(record["CREF"]).strip()
        return bool(referencia) and self.existe_articulo(referencia)

    def calc_nombre_almacen(self, record, related):
        return self.nombre_almacen(self.calc_codalmacen(record, related))

    def calc_disponible_stock(self, record, related):
        # disponible = cantidad - reservada, y no hay reservas porque no hay
        # pedidos de cliente
        return float(record["NSTOCK"] or 0)

    # -- Consultas cacheadas a postgres -----------------------------------

    def ejercicio_de_fecha(self, fecha):

        if fecha not in self._cache_ejercicios:
            cur = self.cursor()
            cur.execute(
                "SELECT codejercicio FROM ejercicios WHERE '%s' BETWEEN fechainicio AND fechafin" % (fecha))
            row = cur.fetchone()
            if row is None:
                # Cada carpeta de facturaplus es un ejercicio y en eneboo solo
                # suele estar dado de alta el que este en curso
                self.crea_ejercicio(fecha[:4])
                cur.execute(
                    "SELECT codejercicio FROM ejercicios WHERE '%s' BETWEEN fechainicio AND fechafin" % (fecha))
                row = cur.fetchone()
            self._cache_ejercicios[fecha] = row[0] if row else fecha[:4]
        return self._cache_ejercicios[fecha]

    def crea_ejercicio(self, anio):
        # Copia la configuracion contable del ejercicio mas antiguo que exista
        if not anio.isdigit() or len(anio) != 4:
            print("No se puede dar de alta el ejercicio " + repr(anio))
            return
        print("Dando de alta el ejercicio " + anio)
        cur = self.cursor()
        cur.execute("INSERT INTO ejercicios (codejercicio, nombre, fechainicio,"
                    " fechafin, estado, longsubcuenta, plancontable, idempresa)"
                    " SELECT '%s', 'EJERCICIO %s', DATE '%s-01-01', DATE '%s-12-31',"
                    " 'ABIERTO', longsubcuenta, plancontable, idempresa"
                    " FROM ejercicios WHERE NOT EXISTS"
                    " (SELECT 1 FROM ejercicios WHERE codejercicio = '%s')"
                    " ORDER BY codejercicio LIMIT 1"
                    % (anio, anio, anio, anio, anio))
        self.connection().commit()

    def impuesto_de_iva(self, iva):
        iva = float(iva or 0)
        if iva not in self._cache_impuestos:
            cur = self.cursor()
            cur.execute("SELECT codimpuesto FROM impuestos WHERE iva = %s"
                        " ORDER BY (codimpuesto = 'GEN') DESC, codimpuesto LIMIT 1" % (iva))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado impuesto con iva " + str(iva))
            self._cache_impuestos[iva] = row[0] if row else None
        return self._cache_impuestos[iva]

    def id_direccion(self, codcliente, direccion):
        key = (codcliente, direccion)
        if key not in self._cache_dirclientes:
            cur = self.cursor()
            cur.execute("SELECT id FROM dirclientes WHERE codcliente = '%s' AND direccion = '%s' LIMIT 1"
                        % (codcliente, direccion.replace("'", "''")))
            row = cur.fetchone()
            self._cache_dirclientes[key] = row[0] if row else None
        return self._cache_dirclientes[key]

    def id_factura(self, codigo):
        if codigo not in self._cache_facturas:
            cur = self.cursor()
            cur.execute(
                "SELECT idfactura FROM facturascli WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado la factura " + codigo)
            self._cache_facturas[codigo] = row[0] if row else None
        return self._cache_facturas[codigo]

    def id_factura_prov(self, codigo):
        if codigo not in self._cache_facturas_prov:
            cur = self.cursor()
            cur.execute(
                "SELECT idfactura FROM facturasprov WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado la factura de proveedor " + codigo)
            self._cache_facturas_prov[codigo] = row[0] if row else None
        return self._cache_facturas_prov[codigo]

    def existe_articulo(self, referencia):
        if referencia not in self._cache_articulos:
            cur = self.cursor()
            cur.execute("SELECT referencia FROM articulos WHERE referencia = '%s'"
                        % (referencia.replace("'", "''")))
            self._cache_articulos[referencia] = cur.fetchone() is not None
        return self._cache_articulos[referencia]

    def impuesto_de_articulo(self, referencia):
        # Las lineas de texto libre no llevan articulo
        if not referencia:
            return (None, None)
        if referencia not in self._cache_impuestos_articulo:
            cur = self.cursor()
            cur.execute("SELECT a.codimpuesto, i.iva FROM articulos a"
                        " LEFT JOIN impuestos i ON i.codimpuesto = a.codimpuesto"
                        " WHERE a.referencia = '%s'" % (referencia.replace("'", "''")))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado el articulo " + referencia)
            self._cache_impuestos_articulo[referencia] = (
                row[0], row[1]) if row else (None, None)
        return self._cache_impuestos_articulo[referencia]

    def provincia_de_codigo(self, codigo):
        # Devuelve (idprovincia, nombre) de eneboo para un codigo de provincia
        # de facturaplus. Las provincias extranjeras (codigos 1001 y
        # siguientes) no existen en eneboo: se queda solo el texto.
        nombre_origen = self.nombre_provincia(codigo)
        if nombre_origen not in self._cache_provincias:
            nombre = self.EQUIVALENCIAS_PROVINCIA.get(
                nombre_origen, nombre_origen)
            row = None
            if nombre:
                cur = self.cursor()
                cur.execute("SELECT idprovincia, provincia FROM provincias"
                            " WHERE upper(provincia) = upper('%s')" % (nombre.replace("'", "''")))
                row = cur.fetchone()
            if row is None and nombre_origen:
                print("La provincia " + nombre_origen + " (codigo " + str(codigo)
                      + ") no existe en eneboo. Se guarda solo el texto")
            self._cache_provincias[nombre_origen] = (
                row[0], row[1]) if row else (None, nombre_origen)
        return self._cache_provincias[nombre_origen]

    def nombre_provincia(self, codigo):
        # Nombre de la provincia en facturaplus, de su propio Provinc.dbf
        if self._provincias_origen is None:
            self._provincias_origen = {}
            table = dbf.Table(self.folder + "/Provinc.dbf", codepage="cp1252")
            table.open()
            for record in table:
                if dbf.is_deleted(record):
                    continue
                nombre = str(record["CNOMPROV"]).strip().strip("()").strip()
                # Facturaplus envuelve el nombre entre parentesis y algunos
                # del extranjero ya traian los suyos
                if nombre.count("(") > nombre.count(")"):
                    nombre += ")"
                self._provincias_origen[self.codigo_provincia(
                    record["CCODPROV"])] = nombre
            table.close()
        return self._provincias_origen.get(self.codigo_provincia(codigo), "")

    def codigo_provincia(self, codigo):
        # En unos ficheros viene como '0028' y en otros como '53'
        return str(codigo or "").strip().lstrip("0") or "0"

    def id_albaran(self, codigo):
        if codigo not in self._cache_albaranes:
            cur = self.cursor()
            cur.execute(
                "SELECT idalbaran FROM albaranescli WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            self._cache_albaranes[codigo] = row[0] if row else None
        return self._cache_albaranes[codigo]

    def id_albaran_por_numero(self, numero, ejercicio):
        # Las lineas de factura solo traen el numero del albaran, que se
        # repite entre ejercicios: hay que acotar por ejercicio
        clave = (numero, ejercicio)
        if clave not in self._cache_albaranes_numero:
            cur = self.cursor()
            cur.execute("SELECT idalbaran FROM albaranescli WHERE numero = '%s'"
                        " AND codejercicio = '%s'" % (numero, ejercicio))
            row = cur.fetchone()
            self._cache_albaranes_numero[clave] = row[0] if row else None
        return self._cache_albaranes_numero[clave]

    def id_albaran_prov(self, codigo):
        if codigo not in self._cache_albaranes_prov:
            cur = self.cursor()
            cur.execute(
                "SELECT idalbaran FROM albaranesprov WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            self._cache_albaranes_prov[codigo] = row[0] if row else None
        return self._cache_albaranes_prov[codigo]

    def id_pedido_prov(self, codigo):
        if codigo not in self._cache_pedidos_prov:
            cur = self.cursor()
            cur.execute(
                "SELECT idpedido FROM pedidosprov WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            self._cache_pedidos_prov[codigo] = row[0] if row else None
        return self._cache_pedidos_prov[codigo]

    def idlinea_pedido_prov(self, idpedido, numero_linea, referencia=""):
        # Las lineas del pedido se cargan en el orden del fichero, asi que la
        # linea n del pedido es la n-esima por id. Si el pedido se modifico
        # despues, la posicion puede no cuadrar: entonces manda el articulo.
        if idpedido not in self._cache_lineas_pedido:
            cur = self.cursor()
            cur.execute("SELECT idlinea, COALESCE(referencia, '')"
                        " FROM lineaspedidosprov WHERE idpedido = %s"
                        " ORDER BY idlinea" % (idpedido))
            self._cache_lineas_pedido[idpedido] = cur.fetchall()
        lineas = self._cache_lineas_pedido[idpedido]
        if numero_linea and numero_linea <= len(lineas):
            idlinea, ref = lineas[numero_linea - 1]
            if not referencia or ref == referencia:
                return idlinea
        for idlinea, ref in lineas:
            if referencia and ref == referencia:
                return idlinea
        return None

    def id_recibo(self, codigo):
        if codigo not in self._cache_recibos:
            cur = self.cursor()
            cur.execute(
                "SELECT idrecibo FROM reciboscli WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado el recibo " + codigo)
            self._cache_recibos[codigo] = row[0] if row else None
        return self._cache_recibos[codigo]

    def id_recibo_prov(self, codigo):
        if codigo not in self._cache_recibos_prov:
            cur = self.cursor()
            cur.execute(
                "SELECT idrecibo FROM recibosprov WHERE codigo = '%s'" % (codigo))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado el recibo de proveedor " + codigo)
            self._cache_recibos_prov[codigo] = row[0] if row else None
        return self._cache_recibos_prov[codigo]

    def divisa_valida(self, coddivisa):
        # En facturaplus hay divisas que no existen en la tabla de divisas
        return self.datos_divisa(coddivisa)[0]

    def tasa_divisa(self, coddivisa):
        # Euros por unidad de divisa, que es como guarda eneboo la tasa
        return self.datos_divisa(coddivisa)[1]

    def datos_divisa(self, coddivisa):
        if coddivisa not in self._cache_divisas:
            cur = self.cursor()
            cur.execute("SELECT coddivisa, tasaconv FROM divisas"
                        " WHERE coddivisa = '%s'" % (coddivisa))
            row = cur.fetchone()
            if row is None and coddivisa == self.PESETAS:
                self.crea_pesetas()
                cur.execute("SELECT coddivisa, tasaconv FROM divisas"
                            " WHERE coddivisa = '%s'" % (coddivisa))
                row = cur.fetchone()
            if row is None:
                print("La divisa " + str(coddivisa) +
                      " no existe. Se usa la de la empresa")
            self._cache_divisas[coddivisa] = (
                row[0], float(row[1])) if row else (None, None)
        return self._cache_divisas[coddivisa]

    def crea_pesetas(self):
        # Los ejercicios anteriores a 2002 estan en pesetas
        print("Dando de alta la divisa " + self.PESETAS)
        cur = self.cursor()
        cur.execute("INSERT INTO divisas (coddivisa, descripcion, tasaconv, cifrasdec,"
                    " codiso, simbolo) VALUES ('%s', 'PESETAS', %s, 0, '724', 'Pta')"
                    % (self.PESETAS, round(1 / self.PESETAS_POR_EURO, 8)))
        self.connection().commit()

    def nombre_almacen(self, codalmacen):
        if codalmacen not in self._cache_almacenes:
            cur = self.cursor()
            cur.execute(
                "SELECT nombre FROM almacenes WHERE codalmacen = '%s'" % (codalmacen))
            row = cur.fetchone()
            if row is None:
                print("No se ha encontrado el almacen " + codalmacen)
            self._cache_almacenes[codalmacen] = row[0] if row else None
        return self._cache_almacenes[codalmacen]

    def existe_serie(self, codserie):
        if codserie not in self._cache_series:
            cur = self.cursor()
            cur.execute("SELECT codserie FROM series WHERE codserie = '%s'"
                        % (codserie.replace("'", "''")))
            self._cache_series[codserie] = cur.fetchone() is not None
        return self._cache_series[codserie]

    def existe_cuenta_banco(self, codcuenta):
        if codcuenta not in self._cache_cuentas_banco:
            cur = self.cursor()
            cur.execute("SELECT codcuenta FROM cuentasbanco WHERE codcuenta = '%s'"
                        % (codcuenta.replace("'", "''")))
            self._cache_cuentas_banco[codcuenta] = cur.fetchone() is not None
        return self._cache_cuentas_banco[codcuenta]

    def existe_agencia(self, codagencia):
        if codagencia not in self._cache_agencias:
            cur = self.cursor()
            cur.execute("SELECT codagencia FROM agenciastrans WHERE codagencia = '%s'"
                        % (codagencia.replace("'", "''")))
            self._cache_agencias[codagencia] = cur.fetchone() is not None
        return self._cache_agencias[codagencia]

    # -- Campos calculados de los maestros nuevos -------------------------

    def expande_plazos(self, record, related, data):
        # Cada forma de pago lleva hasta cinco vencimientos, en parejas
        # porcentaje aplazado / dias
        filas = []
        for i in range(1, 6):
            porcentaje = float(record["NPORC%d" % (i)] or 0)
            if not porcentaje:
                continue
            fila = dict(data)
            fila["dias"] = int(record["NAPL%d" % (i)] or 0)
            fila["aplazado"] = porcentaje
            filas.append(fila)
        if not filas:
            # Las formas de pago "a X dias vista" no reparten porcentajes, solo
            # traen los dias: es un unico vencimiento por el total
            fila = dict(data)
            fila["dias"] = int(float(self.valor_campo(record, "NDIASAPL") or 0))
            fila["aplazado"] = 100.0
            filas.append(fila)
        return filas

    def calc_diaspago_cliente(self, record, related):
        # Los dias fijos de pago del cliente, como lista separada por comas
        # (formato que espera la extension dias_pago)
        dias = []
        for campo in ["NDIA1PAGO", "NDIA2PAGO", "NDIA3PAGO"]:
            dia = int(float(self.valor_campo(record, campo) or 0))
            if dia:
                dias.append(str(dia))
        return ",".join(dias)

    def calc_codserie_cliente(self, record, related):
        codserie = self.valor_campo(record, "CSERIEFACT")
        if codserie and self.existe_serie(codserie):
            return codserie
        return "A"

    def calc_codcuentarem_cliente(self, record, related):
        # La cuenta de remesas es de la empresa: si ese ejercicio no la trae
        # en Cta_rem.dbf el cliente se queda sin ella
        codcuenta = self.valor_campo(record, "CCTAREM")
        if codcuenta and self.existe_cuenta_banco(codcuenta):
            return codcuenta
        return None

    def calc_avisos_cliente(self, record, related):
        aviso = self.valor_campo(record, "CDESCBLOQU")
        bloqueado = self.valor_campo(record, "LBLOQUEADO") in ["S", "1", "T",
                                                               "True"]
        if not aviso:
            return "BLOQUEADO" if bloqueado else ""
        return ("BLOQUEADO: " + aviso) if bloqueado else aviso

    def calc_idempresa(self, record, related):
        return self.id_empresa()

    def calc_codagencia(self, record, related):
        codigo = self.valor_campo(record, "CCODTRAN")
        if codigo and self.existe_agencia(codigo):
            return codigo
        return None

    def filtro_comentario_articulo(self, record, related):
        return bool(self.valor_campo(record, "CCOMENT"))

    def divisa_empresa(self):
        if self._cache_divisa_empresa is None:
            cur = self.cursor()
            cur.execute("SELECT coddivisa FROM empresa ORDER BY id LIMIT 1")
            row = cur.fetchone()
            self._cache_divisa_empresa = row[0] if row else None
        return self._cache_divisa_empresa

    def id_empresa(self):
        if self._cache_empresa is None:
            cur = self.cursor()
            cur.execute("SELECT id FROM empresa ORDER BY id LIMIT 1")
            row = cur.fetchone()
            self._cache_empresa = row[0] if row else None
        return self._cache_empresa

    def format_data(self, data, name, type, length, record):
        # print("format_data A", data, name, type, length)
        if (data is None or data == "") and not name in ["ctadc"]:
            # Hay direcciones con el pais en blanco que son nacionales
            if name == "codpais":
                return "ES"
            return None if type != "string" else ""

        data = self.resolve_data(data, name, record)
        # print("format_data B", data, name, type, length)

        # La resolucion puede dejar el campo sin valor (p.ej. una provincia
        # extranjera, que no existe en eneboo)
        if data is None:
            return None

        if type == "string":
            return data[:length] if length and len(data) > length else data
        elif type == "integer":
            return int(data)
        elif type == "float":
            value = data.replace(",", ".")
            return float(value)
        if type == "boolean":
            return data in ["S", "1", "T", "True", 1, True]
        else:
            return data

    def get_migrations_entities(self):
        return self.get_migrations_schemas().keys()

    def ceros_izquierda(self, length, number):
        number = str(number)
        while (len(number) < length):
            number = "0" + number
        return number

    def get_migrations_schemas(self):
        return {
            "zonasgeo": {
                "file": "Zonas.dbf",
                "fields": {
                    "codzona": ["CCODZONA", "string", 3],
                    "descripcion": ["CNOMZONA", "string", 30]
                }
            },
            "familias": {
                "file": "Familias.dbf",
                "fields": {
                    "codfamilia": ["CCODFAM", "string", 4],
                    "descripcion": ["CNOMFAM", "string", 100]
                }
            },
            "articulos": {
                "file": "Articulo.dbf",
                "fields": {
                    "referencia": ["CREF", "string", 18],
                    "descripcion": ["CDETALLE", "string", 100],
                    "codfamilia": ["CCODFAM", "string", 4],
                    "pvp": ["NPVP", "float"],
                    "codimpuesto": ["GEN"],
                    "secompra": [True],
                    "sevende": [True],
                    "stockmax": ["NSTOCKMAX", "float"],
                    "stockmin": ["NSTOCKMIN", "float"],
                    # controlstock = permitir ventas sin stock
                    "controlstock": [True],
                    # nostock = no se lleva control de stock del articulo
                    "nostock": [False],
                    "stockcomp": [False],
                }
            },
            "formaspago": {
                "file": "Fpago.dbf",
                "fields": {
                    "codpago": ["CCODPAGO", "string", 10],
                    "descripcion": ["CDESPAGO", "string", 30],
                    "genrecibos": ["Emitidos"],
                }
            },
            # Vencimientos de cada forma de pago: sin esto los recibos de un
            # documento nuevo saldrian todos a la fecha del documento
            "plazos": {
                "file": "Fpago.dbf",
                "expansion": "plazos",
                "fields": {
                    "codpago": ["CCODPAGO", "string", 10],
                }
            },
            "agentes": {
                "file": "Agentes.dbf",
                "fields": {
                    "codagente": ["CCODAGE", "string", 10],
                    "nombre": ["CNBRAGE", "string", 50],
                    "apellidos": ["CAPEAGE", "string", 100],
                    "nombreap": ["@nombreap_agente", "string", 150],
                    "dnicif": ["CDNINIF", "string", 15],
                    "porcomision": ["NCOM1", "float"],
                    "irpf": ["NIRPFAGE", "float"],
                    "direccion": ["CDIRAGE", "string", 100],
                    "ciudad": ["CPOBAGE", "string", 50],
                    "codpostal": ["CPTLAGE", "string", 10],
                    "idprovincia": ["CCODPROV", "integer"],
                    "provincia": ["CCODPROV", "string", 100],
                    "codpais": ["CNACAGE", "string", 2],
                    "telefono": ["CTFOAGE", "string", 30],
                    "fax": ["CFAXAGE", "string", 30],
                    "email": ["EMAIL", "string", 100]
                }
            },
            "gruposclientes": {
                "file": "Grupcli.dbf",
                "fields": {
                    "codgrupo": ["CCODIGO", "string", 6],
                    "nombre": ["CDESCRIP", "string", 100]
                }
            },
            # Cuenta de la empresa desde la que se remesan los recibos
            "cuentasbanco": {
                "file": "Cta_rem.dbf",
                "fields": {
                    "codcuenta": ["CCTAREM", "string", 6],
                    "descripcion": ["CNOMCTA", "string", 100],
                    "ctaentidad": ["CENTIDAD", "string", 4],
                    "ctaagencia": ["CAGENCIA", "string", 4],
                    "ctadc": ["CIBAN", "string", 34],
                    "cuenta": ["CCUENTA", "string", 10],
                    "iban": ["CIBAN", "string", 34],
                    "codigocuenta": ["CIBAN", "string", 30],
                    "codsubcuenta": ["CCTACONT", "string", 15],
                    "sufijo": ["CSUFIJO", "string", 3],
                    "codpais": ["ES"],
                    "obsoleta": [False],
                    "metalico": [False],
                    "idempresa": ["@idempresa", "integer"]
                }
            },
            # Agencias de transporte (extension ag_trans_base)
            "agenciastrans": {
                "file": "Transpor.dbf",
                "fields": {
                    "codagencia": ["CCODTRAN", "string", 40],
                    "descripcion": ["CNOMTRAN", "string", 100],
                    "cifnif": ["CDNICIF", "string", 20],
                    "telefono": ["CTLFTRAN", "string", 30]
                }
            },
            "sedesagencia": {
                "file": "Transpor.dbf",
                "fields": {
                    "codagencia": ["CCODTRAN", "string", 40],
                    "descripcion": ["CNOMTRAN", "string", 100],
                    "direccion": ["CDIRTRAN", "string", 100],
                    "codpostal": ["CPTLTRAN", "string", 10],
                    "ciudad": ["CPOBTRAN", "string", 100],
                    "idprovincia": ["CCODPROV", "integer"],
                    "provincia": ["CCODPROV", "string", 100],
                    "codpais": ["CNACTRAN", "string", 20]
                }
            },
            "clientes": {
                "file": "Clientes.dbf",
                "fields": {
                    "codcliente": ["CCODCLI", "string", 6],
                    "nombre": ["CNOMCLI", "string", 100],
                    "cifnif": ["CDNICIF", "string", 20],
                    "nombrecomercial": ["CNOMCOM", "string", 100],
                    "telefono1": ["CTFO1CLI", "string", 30],
                    "contacto": ["CCONTACTO", "string", 100],
                    "observaciones": ["COBSCLI", "string", 50],
                    "codpago": ["CCODPAGO", "string", 10],
                    "ivaincluido": ["LIVAINCL", "boolean"],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "recargo": ["LREQ", "boolean"],
                    "telefono2": ["CTFO2CLI", "string", 30],
                    "fax": ["CFAXCLI", "string", 30],
                    "email": ["EMAIL", "string", 100],
                    "codsubcuenta": ["CSUBCTA", "string", 10],
                    "codagente": ["CCODAGE", "string", 10],
                    "regimeniva":  ["General"],
                    "codserie": ["@codserie_cliente", "string", 2],
                    "tipoidfiscal": ["NIF"],
                    "codgrupo": ["CCODGRUP", "string", 6],
                    "codcuentarem": ["@codcuentarem_cliente", "string", 6],
                    # Dias fijos de pago del cliente (extension dias_pago)
                    "diaspago": ["@diaspago_cliente", "string", 15],
                    "buscardia": ["Posterior"],
                    "ely_avisos": ["@avisos_cliente", "string"],
                    "codgrupoivaneg": ["@codgrupoivaneg", "string", 20]
                },
                "post_sql": [
                    # Hay clientes en grupos que no estan en Grupcli.dbf
                    "INSERT INTO gruposclientes (codgrupo, nombre)"
                    " SELECT DISTINCT c.codgrupo, 'GRUPO ' || c.codgrupo"
                    " FROM clientes c WHERE COALESCE(c.codgrupo, '') <> ''"
                    " AND NOT EXISTS (SELECT 1 FROM gruposclientes g"
                    " WHERE g.codgrupo = c.codgrupo)"
                ]
            },
            "dirclientes": {
                "file": "Dircli.dbf",
                "fields": {
                    "descripcion": ["CDIRCLI", "string", 100],
                    "domfacturacion": ["CIDENDIR", "boolean"],
                    "domenvio": ["CIDENDIR", "boolean"],
                    "direccion": ["CDIRCLI", "string", 100],
                    "codpostal": ["CPTLCLI", "string", 10],
                    "codcliente": ["CCODCLI", "string", 6],
                    "ciudad": ["CPOBCLI", "string", 100],
                    "idprovincia": ["CCODPROV", "integer"],
                    "provincia": ["CCODPROV", "string", 100],
                    "codpais": ["CNACCLI", "string", 2],
                    "telefono": ["CTFO1CLI", "string", 30],
                    "codcliente": ["CCODCLI", "string", 6]
                }
            },
            "cuentasbcocli": {
                "file": "BancosCl.dbf",
                "fields": {
                    "codcuenta": [None],  # cal
                    "iban": ["CIBAN", "string", 34],
                    "ctaentidad": ["CENTIDAD", "string", 4],
                    "ctaagencia": ["CAGENCIA", "string", 4],
                    "cuenta": ["CCTA", "string", 10],
                    "ctadc": ["CIBAN", "string", 34],  # cal
                    "codcliente": ["CCODCLI", "string", 6],
                    "codpais": ["CNACBCO"],
                    "codigocuenta": ["CIBAN", "string", 30]

                },
                "post_sql": [
                    # Cuenta de domiciliacion del cliente, la suya cuando solo
                    # tiene una. Sin esto no se pueden domiciliar los recibos.
                    "UPDATE clientes c SET codcuentadom = b.codcuenta"
                    " FROM (SELECT codcliente, MIN(codcuenta) AS codcuenta,"
                    " count(*) AS cuentas FROM cuentasbcocli GROUP BY 1) b"
                    " WHERE b.codcliente = c.codcliente AND b.cuentas = 1"
                ]
            },
            # Costes y referencias de los articulos por proveedor
            "articulosprov": {
                "file": "Precprov.dbf",
                "filtro": "proveedor_existe",
                "lookups": {
                    "pro": {
                        "file": "Proveedo.dbf",
                        "key": ["CCODPRO"],
                        "on": ["CCODPRO"]
                    }
                },
                "fields": {
                    "referencia": ["CREF", "string", 18],
                    "codproveedor": ["CCODPRO", "string", 6],
                    "nombre": ["pro.CNOMPRO", "string", 100],
                    "refproveedor": ["CREFPROV", "string", 18],
                    "descripcionprov": ["CDETALLE", "string", 100],
                    "coste": ["NCOSTEDIV", "float"],
                    "coddivisa": ["@coddivisa_compra", "string", 3],
                    "plazo": ["NPZOREP", "integer"],
                    "pordefecto": ["LHABITUAL", "boolean"],
                    "requiereembalajes": [False],
                    "fechaalta": ["@fecha_alta", "date"],
                    "horaalta": ["@hora", "string", 8]
                }
            },
            # Precios especiales por cliente y articulo (atipicas). Los campos
            # dtopor, fechaini y fechafin los anade el parche de fun_elyplast.
            "articuloscli": {
                "file": "Atipicas.dbf",
                "lookups": {
                    "cli": {
                        "file": "Clientes.dbf",
                        "key": ["CCODCLI"],
                        "on": ["CCODCLI"]
                    },
                    "art": {
                        "file": "Articulo.dbf",
                        "key": ["CREF"],
                        "on": ["CREF"]
                    }
                },
                "fields": {
                    "codcliente": ["CCODCLI", "string", 6],
                    "referencia": ["CREF", "string", 18],
                    "nombre": ["cli.CNOMCLI", "string", 100],
                    "pvp": ["@pvp_atipica", "float"],
                    "dtopor": ["NDTO", "float"],
                    "fechaini": ["DFECINI", "date"],
                    "fechafin": ["DFECFIN", "date"],
                    "usartarifa": [False]
                }
            },
            "proveedores": {
                "file": "Proveedo.dbf",
                "fields": {
                    "codproveedor": ["CCODPRO", "string", 6],
                    "nombre": ["CNOMPRO", "string", 100],
                    "cifnif": ["CNIFDNI", "string", 20],
                    "nombrecomercial": ["CNOMPRO", "string", 100],
                    "telefono1": ["CTFO1PRO", "string", 30],
                    "contacto": ["CPERCONT", "string", 100],
                    "codpago": ["CCODPAGO", "string", 10],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "codserie": ["A"],
                    "regimeniva": ["General"],
                    "telefono2": ["CTFO2PRO", "string", 30],
                    "fax": ["CFAX", "string", 30],
                    "codsubcuenta": ["CSUBCTA", "string", 10],
                    "tipoidfiscal": ["NIF"],
                    "codgrupoivaneg": ["NACIONAL"]
                },
            },
            "dirproveedores": {
                "file": "Proveedo.dbf",
                "fields": {
                    "descripcion": ["CDIRPRO", "string", 100],
                    "direccionppal": [True],
                    "direccion": ["CDIRPRO", "string", 100],
                    "codpostal": ["CPTLPRO", "string", 10],
                    "ciudad": ["CPOBPRO", "string", 100],
                    "idprovincia": ["CCODPROV", "integer"],
                    "provincia": ["CCODPROV", "string", 100],
                    "codpais": ["CNACPRO", "string", 2],
                    "telefono": ["CTFO1PRO", "string", 30],
                    "codproveedor": ["CCODPRO", "string", 6]
                }
            },
            # Cabeceras de albaran. Se fuerza idalbaran con el numero de
            # albaran del dbf para poder enlazar las lineas sin consultas.
            "albaranescli": {
                "filtro": "albaran_valido",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "cache": "_cache_albaranes",
                    "reasignar": [
                        "UPDATE lineasfacturascli SET idalbaran = %(nuevo)s"
                        " WHERE idalbaran = %(viejo)s",
                    ],
                    "clave": "codigo",
                    "id": "idalbaran",
                    "borrar_hijas": [
                        "DELETE FROM lineasalbaranescli WHERE idalbaran = %(id)s",
                    ],
                },
                "file": "Albclit.dbf",
                "pre_sql": [
                    # Serie B: albaranes intracomunitarios sin iva
                    "INSERT INTO series (codserie, descripcion, irpf, siniva, simplificada)"
                    " SELECT 'B', 'SERIE B - EXENTA', 0, true, false"
                    " WHERE NOT EXISTS (SELECT 1 FROM series WHERE codserie = 'B')",
                    # Impuesto al 0% para las lineas de los albaranes exentos
                    "INSERT INTO impuestos (codimpuesto, descripcion, iva, recargo, habilitartipos)"
                    " SELECT 'EXE', 'EXENTO', 0, 0, false"
                    " WHERE NOT EXISTS (SELECT 1 FROM impuestos WHERE iva = 0)"
                ],
                "lookups": {
                    "cli": {
                        "file": "Clientes.dbf",
                        "key": ["CCODCLI"],
                        "on": ["CCODCLI"]
                    },
                    "dir": {
                        "file": "Dircli.dbf",
                        "key": ["CCODCLI", "CIDENDIR"],
                        "on": ["CCODCLI", "CIDENDIR"],
                        "normaliza": True,
                        # Si no existe esa direccion se usa la principal
                        "fallback": {"CIDENDIR": "0"}
                    },
                    "base": {
                        "file": "Albclib.dbf",
                        "key": ["NNUMALB"],
                        "on": ["NNUMALB"]
                    }
                },
                "fields": {
                    "codigo": ["@codigo_albaran", "string", 12],
                    "numero": ["NNUMALB", "string", 12],
                    "codserie": ["CSERIE", "string", 2],
                    "codejercicio": ["@ejercicio", "string", 4],
                    "fecha": ["DFECALB", "date"],
                    "hora": ["@hora", "string", 8],
                    "fechaalta": ["@fecha_alta", "date"],
                    "horaalta": ["@hora", "string", 8],
                    "ptefactura": ["@ptefactura", "boolean"],
                    "idfactura": [0],
                    "codcliente": ["CCODCLI", "string", 6],
                    "nombrecliente": ["cli.CNOMCLI", "string", 100],
                    "cifnif": ["cli.CDNICIF", "string", 20],
                    "coddir": ["@coddir", "integer"],
                    "direccion": ["dir.CDIRCLI", "string", 100],
                    "codpostal": ["dir.CPTLCLI", "string", 10],
                    "ciudad": ["dir.CPOBCLI", "string", 100],
                    "idprovincia": ["dir.CCODPROV", "integer"],
                    "provincia": ["dir.CCODPROV", "string", 100],
                    "codpais": ["@codpais", "string", 2],
                    "codpago": ["CCODPAGO", "string", 10],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "neto": ["NTOTNETO", "float"],
                    "totaliva": ["NTOTALIVA", "float"],
                    "totalirpf": ["NTOTIRPF", "float"],
                    "totalrecargo": ["NTOTALREC", "float"],
                    "total": ["NTOTFAC", "float"],
                    "totaleuros": ["@totaleuros_albaran", "float"],
                    "irpf": [0],
                    "recfinanciero": [0],
                    "deabono": [False],
                    "codalmacen": ["@codalmacen", "string", 4],
                    "codagente": ["CCODAGE", "string", 10],
                    "porcomision": ["NCOMISION", "float"],
                    "observaciones": ["@observaciones", "string"],
                    "codagencia": ["@codagencia", "string", 40],
                    "regimeniva": ["@regimeniva", "string", 20],
                    "codgrupoivaneg": ["@codgrupoivaneg", "string", 20]
                },
                "post_sql": [
                    # Series y ejercicios de los albaranes migrados que aun no
                    # tengan secuencia creada
                    "INSERT INTO secuenciasejercicios (codserie, codejercicio, npedidoprov,"
                    " nalbaranprov, nfacturaprov, npresupuestocli, npedidocli, nalbarancli, nfacturacli)"
                    " SELECT DISTINCT a.codserie, a.codejercicio, 1, 1, 1, 1, 1, 1, 1"
                    " FROM albaranescli a"
                    " WHERE NOT EXISTS (SELECT 1 FROM secuenciasejercicios s"
                    " WHERE s.codserie = a.codserie AND s.codejercicio = a.codejercicio)",
                    # El siguiente albaran debe continuar la numeracion migrada
                    "UPDATE secuenciasejercicios s SET nalbarancli = m.siguiente"
                    " FROM (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM albaranescli GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND s.nalbarancli < m.siguiente",
                    "UPDATE secuencias q SET valor = m.siguiente, valorout = m.siguiente"
                    " FROM secuenciasejercicios s,"
                    " (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM albaranescli GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND q.nombre = 'nalbarancli' AND q.id = s.id"
                    " AND COALESCE(q.valor, 0) < m.siguiente"
                ]
            },
            "lineasalbaranescli": {
                "obligatorios": ["idalbaran"],
                "filtro": "albaran_valido",
                "documental": True,
                "file": "Albclil.dbf",
                "lookups": {
                    "alb": {
                        "file": "Albclit.dbf",
                        "key": ["NNUMALB"],
                        "on": ["NNUMALB"]
                    },
                    "base": {
                        "file": "Albclib.dbf",
                        "key": ["NNUMALB"],
                        "on": ["NNUMALB"]
                    }
                },
                "fields": {
                    "idalbaran": ["@idalbaran_linea_albaran", "integer"],
                    "referencia": ["@referencia_linea", "string", 18],
                    "descripcion": ["@descripcion_linea", "string", 100],
                    "cantidad": ["@cantidad_linea", "float"],
                    "pvpunitario": ["@pvpunitario_linea", "float"],
                    "pvpsindto": ["@pvpsindto_linea", "float"],
                    "pvptotal": ["@pvptotal_linea", "float"],
                    "dtopor": ["@dtopor_linea", "float"],
                    "dtolineal": ["@dtolineal_linea", "float"],
                    "iva": ["@iva_linea", "float"],
                    "codimpuesto": ["@codimpuesto", "string", 10],
                    # El recargo de equivalencia solo esta en el desglose
                    "recargo": ["@recargo_linea", "float"],
                    "porcomision": ["NCOMISION", "float"],
                    "idpedido": [0],
                    "idlineapedido": [0],
                    "irpf": [0]
                }
            },
            "facturascli": {
                "filtro": "factura_valida",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "clave": "codigo",
                    "id": "idfactura",
                    "cache": "_cache_facturas",
                    "borrar_hijas": [
                        "DELETE FROM pagosdevolcli WHERE idrecibo IN"
                        " (SELECT idrecibo FROM reciboscli WHERE idfactura = %(id)s)",
                        "DELETE FROM reciboscli WHERE idfactura = %(id)s",
                        "DELETE FROM lineasivafactcli WHERE idfactura = %(id)s",
                        "DELETE FROM lineasfacturascli WHERE idfactura = %(id)s",
                    ],
                    # El id lo pone el serial: hay que repuntar los albaranes
                    "reasignar": [
                        "UPDATE albaranescli SET idfactura = %(nuevo)s WHERE idfactura = %(viejo)s",
                    ],
                },
                "file": "Facclit.dbf",
                "pre_sql": [
                    # Serie R: facturas rectificativas
                    "INSERT INTO series (codserie, descripcion, irpf, siniva, simplificada)"
                    " SELECT 'R', 'SERIE R - RECTIFICATIVAS', 0, false, false"
                    " WHERE NOT EXISTS (SELECT 1 FROM series WHERE codserie = 'R')"
                ],
                "lookups": {
                    "cli": {
                        "file": "Clientes.dbf",
                        "key": ["CCODCLI"],
                        "on": ["CCODCLI"]
                    },
                    "dir": {
                        "file": "Dircli.dbf",
                        "key": ["CCODCLI", "CIDENDIR"],
                        "on": ["CCODCLI", "CIDENDIR"],
                        "normaliza": True,
                        "fallback": {"CIDENDIR": "0"}
                    },
                    "base": {
                        "file": "Facclib.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "codigo": ["@codigo_factura", "string", 12],
                    "numero": ["NNUMFAC", "string", 12],
                    "codserie": ["CSERIE", "string", 2],
                    "codejercicio": ["@ejercicio_factura", "string", 4],
                    "fecha": ["DFECFAC", "date"],
                    "hora": ["@hora", "string", 8],
                    "fechaalta": ["@fecha_alta", "date"],
                    "horaalta": ["@hora", "string", 8],
                    "codcliente": ["CCODCLI", "string", 6],
                    # La cabecera de la factura ya guarda los datos fiscales
                    "nombrecliente": ["CNOMCLI", "string", 100],
                    "cifnif": ["CDNICIF", "string", 20],
                    "coddir": ["@coddir", "integer"],
                    "direccion": ["CDIRCLI", "string", 100],
                    "codpostal": ["CPTLCLI", "string", 10],
                    "ciudad": ["CPOBCLI", "string", 100],
                    "idprovincia": ["CCODPROV", "integer"],
                    "provincia": ["CCODPROV", "string", 100],
                    "codpais": ["@codpais", "string", 2],
                    "codpago": ["CCODPAGO", "string", 10],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "neto": ["NTOTNETO", "float"],
                    "totaliva": ["NTOTALIVA", "float"],
                    "totalrecargo": ["NTOTALREC", "float"],
                    "irpf": ["NIRPF", "float"],
                    "totalirpf": ["NTOTIRPF", "float"],
                    "recfinanciero": ["@recfinanciero_factura", "float"],
                    "total": ["NTOTFAC", "float"],
                    "totaleuros": ["@totaleuros_factura", "float"],
                    "codalmacen": ["@codalmacen", "string", 4],
                    "codagente": ["CCODAGE", "string", 10],
                    "porcomision": ["NCOMISION", "float"],
                    "observaciones": ["@observaciones", "string"],
                    "codagencia": ["@codagencia", "string", 40],
                    "regimeniva": ["@regimeniva", "string", 20],
                    "codgrupoivaneg": ["@codgrupoivaneg", "string", 20],
                    "deabono": ["@deabono_factura", "boolean"],
                    "automatica": ["@automatica_factura", "boolean"],
                    "estado_firma": ["PRE_Verifactu"],
                    # La contabilidad de 2025 esta en facturaplus
                    "nogenerarasiento": [True],
                    "editable": [True],
                    "excluir303": [False],
                    "manual340": [False],
                    "servicios": [False],
                    "simplificada": [False],
                    "tpv": [False],
                    "clavemodelo349": ["Auto"],
                    "desglose340": [1]
                },
                "post_sql": [
                    "INSERT INTO secuenciasejercicios (codserie, codejercicio, npedidoprov,"
                    " nalbaranprov, nfacturaprov, npresupuestocli, npedidocli, nalbarancli, nfacturacli)"
                    " SELECT DISTINCT f.codserie, f.codejercicio, 1, 1, 1, 1, 1, 1, 1"
                    " FROM facturascli f"
                    " WHERE NOT EXISTS (SELECT 1 FROM secuenciasejercicios s"
                    " WHERE s.codserie = f.codserie AND s.codejercicio = f.codejercicio)",
                    # La siguiente factura debe continuar la numeracion migrada
                    "UPDATE secuenciasejercicios s SET nfacturacli = m.siguiente"
                    " FROM (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM facturascli GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND s.nfacturacli < m.siguiente",
                    "UPDATE secuencias q SET valor = m.siguiente, valorout = m.siguiente"
                    " FROM secuenciasejercicios s,"
                    " (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM facturascli GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND q.nombre = 'nfacturacli' AND q.id = s.id"
                    " AND COALESCE(q.valor, 0) < m.siguiente"
                ]
            },
            "lineasfacturascli": {
                "obligatorios": ["idfactura"],
                "filtro": "factura_valida",
                "documental": True,
                "file": "Facclil.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facclit.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    },
                    "base": {
                        "file": "Facclib.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "idfactura": ["@idfactura", "integer"],
                    # El albaran del que sale la linea (albaranescli.idalbaran
                    # se migro forzado al numero de albaran)
                    "idalbaran": ["@idalbaran_linea", "integer"],
                    "referencia": ["@referencia_linea", "string", 18],
                    "descripcion": ["@descripcion_linea", "string", 100],
                    "cantidad": ["@cantidad_linea", "float"],
                    "pvpunitario": ["@pvpunitario_linea", "float"],
                    "pvpsindto": ["@pvpsindto_linea", "float"],
                    "pvptotal": ["@pvptotal_linea", "float"],
                    "dtopor": ["@dtopor_linea", "float"],
                    "dtolineal": ["@dtolineal_linea", "float"],
                    "iva": ["@iva_linea", "float"],
                    "codimpuesto": ["@codimpuesto", "string", 10],
                    "recargo": ["@recargo_linea", "float"],
                    "porcomision": ["NCOMISION", "float"],
                    "irpf": [0]
                }
            },
            # Desglose de iva de la factura: una fila por tipo de iva
            "lineasivafactcli": {
                "obligatorios": ["idfactura"],
                "filtro": "factura_valida",
                "documental": True,
                "file": "Facclib.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facclit.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "idfactura": ["@idfactura", "integer"],
                    "iva": ["NIVA", "float"],
                    "recargo": ["NREC", "float"],
                    "neto": ["NBASE", "float"],
                    "totaliva": ["NIMPIVA", "float"],
                    "totalrecargo": ["NIMPREC", "float"],
                    "totallinea": ["@totallinea_iva", "float"],
                    "codimpuesto": ["@codimpuesto", "string", 10]
                }
            },
            "reciboscli": {
                "filtro": "factura_valida",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "clave": "codigo",
                    "id": "idrecibo",
                    "cache": "_cache_recibos",
                    "borrar_hijas": [
                        "DELETE FROM pagosdevolcli WHERE idrecibo = %(id)s",
                    ],
                },
                "file": "Recibos.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facclit.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    },
                    "cli": {
                        "file": "Clientes.dbf",
                        "key": ["CCODCLI"],
                        "on": ["CCODCLI"]
                    },
                    # Los recibos no llevan direccion, se usa la de su factura
                    "dir": {
                        "file": "Dircli.dbf",
                        "key": ["CCODCLI", "CIDENDIR"],
                        "on": ["CCODCLI", "fac.CIDENDIR"],
                        "normaliza": True,
                        "fallback": {"fac.CIDENDIR": "0"}
                    }
                },
                "fields": {
                    "idfactura": ["@idfactura", "integer"],
                    "codigo": ["@codigo_recibo", "string", 20],
                    "numero": ["CCONTADOR", "integer"],
                    "fecha": ["DFECEXPED", "date"],
                    "fechav": ["DFECVCTO", "date"],
                    "importe": ["NIMPORTE", "float"],
                    "importeeuros": ["@importeeuros_recibo", "float"],
                    # Facturaplus no guarda la fecha de cobro
                    "estado": ["@estado_recibo", "string", 15],
                    "situacion": ["En cartera"],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "codcliente": ["CCODCLI", "string", 6],
                    "nombrecliente": ["fac.CNOMCLI", "string", 100],
                    "cifnif": ["fac.CDNICIF", "string", 20],
                    "coddir": ["@coddir", "integer"],
                    "direccion": ["fac.CDIRCLI", "string", 100],
                    "codpostal": ["fac.CPTLCLI", "string", 10],
                    "ciudad": ["fac.CPOBCLI", "string", 100],
                    # reciboscli no tiene idprovincia, solo el texto
                    "provincia": ["fac.CCODPROV", "string", 100],
                    "codpais": ["@codpais", "string", 2],
                    "codpago": ["fac.CCODPAGO", "string", 10],
                    "codagente": ["fac.CCODAGE", "string", 10],
                    "idempresa": ["@idempresa", "integer"],
                    "idremesa": [0]
                },
                "post_sql": [
                    # Igual que hace la tesoreria al cobrar: la factura con
                    # algun recibo pagado deja de ser editable
                    "UPDATE facturascli f SET editable = false"
                    " WHERE EXISTS (SELECT 1 FROM reciboscli r"
                    " WHERE r.idfactura = f.idfactura AND r.estado = 'Pagado')"
                ]
            },
            # Cobros de los recibos de cliente, que cuelgan del recibo
            "pagosdevolcli": {
                "obligatorios": ["idrecibo"],
                "filtro": "factura_valida",
                "documental": True,
                "file": "Pagdev.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facclit.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "idrecibo": ["@idrecibo_pago", "integer"],
                    "fecha": ["DFECHA", "date"],
                    "tipo": ["@tipo_pagodevol", "string", 20],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "codsubcuenta": ["CSCTACOBRO", "string", 15],
                    "descripcion": ["Cobro importado de FacturaPlus"],
                    "editable": [True],
                    # La contabilidad de los ejercicios migrados esta en
                    # facturaplus
                    "nogenerarasiento": [True],
                    "tpv": [False]
                },
                "post_sql": [
                    # La fecha de cobro del recibo sale de su pago
                    "UPDATE reciboscli r SET fechapago = p.fecha"
                    " FROM pagosdevolcli p"
                    " WHERE p.idrecibo = r.idrecibo AND p.tipo = 'Pago'"
                ]
            },
            # Pedidos de compra. Facturaplus no guarda iva en ellos: el tipo
            # sale del articulo y los totales se cuadran en el post_sql.
            "pedidosprov": {
                "filtro": "pedido_valido",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "cache": "_cache_pedidos_prov",
                    "reasignar": [
                        "UPDATE lineasalbaranesprov SET idpedido = %(nuevo)s"
                        " WHERE idpedido = %(viejo)s",
                    ],
                    "clave": "codigo",
                    "id": "idpedido",
                    "borrar_hijas": [
                        "DELETE FROM lineaspedidosprov WHERE idpedido = %(id)s",
                    ],
                },
                "file": "Pedprot.dbf",
                "lookups": {
                    "pro": {
                        "file": "Proveedo.dbf",
                        "key": ["CCODPRO"],
                        "on": ["CCODPRO"]
                    }
                },
                "fields": {
                    "codigo": ["@codigo_pedido", "string", 12],
                    "numero": ["NNUMPED", "string", 12],
                    "codserie": ["A"],
                    "codejercicio": ["@ejercicio_pedido", "string", 4],
                    "fecha": ["DFECPED", "date"],
                    "fechaentrada": ["@fechaentrada_pedido", "date"],
                    "fechaalta": ["DFECPED", "date"],
                    "codproveedor": ["CCODPRO", "string", 6],
                    "nombre": ["pro.CNOMPRO", "string", 100],
                    "cifnif": ["pro.CNIFDNI", "string", 20],
                    "codpago": ["CCODPAGO", "string", 10],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "codalmacen": ["@codalmacen", "string", 4],
                    "neto": ["NTOTPED", "float"],
                    "total": ["NTOTPED", "float"],
                    "totaleuros": ["NTOTPED", "float"],
                    "totaliva": [0],
                    "totalirpf": [0],
                    "totalrecargo": [0],
                    "irpf": [0],
                    "recfinanciero": [0],
                    "observaciones": ["@observaciones", "string"],
                    "servido": ["@servido_pedido", "string", 10],
                    "editable": ["@editable_pedido", "boolean"],
                    "codgrupoivaneg": ["@codgrupoivaneg", "string", 20]
                },
                "post_sql": [
                    "INSERT INTO secuenciasejercicios (codserie, codejercicio, npedidoprov,"
                    " nalbaranprov, nfacturaprov, npresupuestocli, npedidocli, nalbarancli, nfacturacli)"
                    " SELECT DISTINCT p.codserie, p.codejercicio, 1, 1, 1, 1, 1, 1, 1"
                    " FROM pedidosprov p"
                    " WHERE NOT EXISTS (SELECT 1 FROM secuenciasejercicios s"
                    " WHERE s.codserie = p.codserie AND s.codejercicio = p.codejercicio)",
                    # El siguiente pedido debe continuar la numeracion migrada
                    "UPDATE secuenciasejercicios s SET npedidoprov = m.siguiente"
                    " FROM (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM pedidosprov GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND s.npedidoprov < m.siguiente",
                    "UPDATE secuencias q SET valor = m.siguiente, valorout = m.siguiente"
                    " FROM secuenciasejercicios s,"
                    " (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM pedidosprov GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND q.nombre = 'npedidoprov' AND q.id = s.id"
                    " AND COALESCE(q.valor, 0) < m.siguiente"
                ]
            },
            "lineaspedidosprov": {
                "obligatorios": ["idpedido"],
                "filtro": "pedido_valido",
                "documental": True,
                "file": "Pedprol.dbf",
                "lookups": {
                    "ped": {
                        "file": "Pedprot.dbf",
                        "key": ["NNUMPED"],
                        "on": ["NNUMPED"]
                    }
                },
                "fields": {
                    "idpedido": ["@idpedido_linea_pedido", "integer"],
                    "referencia": ["@referencia_linea", "string", 18],
                    "descripcion": ["@descripcion_linea", "string", 100],
                    "cantidad": ["@cantidad_pedida", "float"],
                    "pvpunitario": ["@pvpunitario_compra", "float"],
                    "pvpsindto": ["@pvpsindto_linea", "float"],
                    "pvptotal": ["@pvptotal_linea", "float"],
                    "dtopor": ["@dtopor_linea", "float"],
                    "dtolineal": ["@dtolineal_linea", "float"],
                    "iva": ["@iva_articulo", "float"],
                    "codimpuesto": ["@codimpuesto_articulo", "string", 10],
                    # Cantidad ya recibida y linea cerrada si no queda nada
                    "totalenalbaran": ["@totalenalbaran", "float"],
                    "cerrada": ["@cerrada_linea", "boolean"]
                },
                "post_sql": [
                    # Si se ha rehecho un pedido, sus lineas tienen ids nuevos y
                    # los albaranes de compra de otros ejercicios apuntaban a
                    # los viejos
                    "UPDATE lineasalbaranesprov l SET idlineapedido ="
                    " (SELECT lp.idlinea FROM lineaspedidosprov lp"
                    " WHERE lp.idpedido = l.idpedido"
                    " AND COALESCE(lp.referencia, '') = COALESCE(l.referencia, '')"
                    " ORDER BY lp.idlinea LIMIT 1)"
                    " WHERE l.idlineapedido IS NOT NULL AND NOT EXISTS"
                    " (SELECT 1 FROM lineaspedidosprov lp"
                    " WHERE lp.idlinea = l.idlineapedido)",
                    # Facturaplus no guarda el iva del pedido de compra: se
                    # cuadra como lo hace masterpedidosprov.qs, agrupando por
                    # tipo de iva y redondeando por grupo
                    "UPDATE pedidosprov p SET totaliva = t.totaliva,"
                    " total = round((p.neto + t.totaliva - COALESCE(p.totalirpf, 0)"
                    " + COALESCE(p.totalrecargo, 0))::numeric, 2),"
                    " totaleuros = round((p.neto + t.totaliva - COALESCE(p.totalirpf, 0)"
                    " + COALESCE(p.totalrecargo, 0))::numeric, 2) * p.tasaconv"
                    " FROM (SELECT idpedido, sum(cuota) AS totaliva FROM"
                    " (SELECT idpedido, round((sum(pvptotal) * COALESCE(iva, 0) / 100)::numeric, 2) AS cuota"
                    " FROM lineaspedidosprov GROUP BY idpedido, iva) g"
                    " GROUP BY idpedido) t"
                    " WHERE t.idpedido = p.idpedido",
                ]
            },
            "albaranesprov": {
                "filtro": "albaran_valido",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "cache": "_cache_albaranes_prov",
                    "reasignar": [
                        "UPDATE lineasfacturasprov SET idalbaran = %(nuevo)s"
                        " WHERE idalbaran = %(viejo)s",
                    ],
                    "clave": "codigo",
                    "id": "idalbaran",
                    "borrar_hijas": [
                        "DELETE FROM lineasalbaranesprov WHERE idalbaran = %(id)s",
                    ],
                },
                "file": "Albprot.dbf",
                "lookups": {
                    "pro": {
                        "file": "Proveedo.dbf",
                        "key": ["CCODPRO"],
                        "on": ["CCODPRO"]
                    }
                },
                "fields": {
                    "codigo": ["@codigo_albaran_prov", "string", 12],
                    "numero": ["NNUMALB", "string", 12],
                    "codserie": ["CSERIE", "string", 2],
                    "codejercicio": ["@ejercicio_albaran_prov", "string", 4],
                    "fecha": ["DFECALB", "date"],
                    "hora": ["@hora", "string", 8],
                    "fechaalta": ["DFECALB", "date"],
                    "codproveedor": ["CCODPRO", "string", 6],
                    "nombre": ["pro.CNOMPRO", "string", 100],
                    "cifnif": ["pro.CNIFDNI", "string", 20],
                    # Numero de albaran que le da el proveedor
                    "numproveedor": ["SUALBARAN", "string", 12],
                    "codpago": ["CCODPAGO", "string", 10],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "codalmacen": ["@codalmacen", "string", 4],
                    "neto": ["NTOTALB", "float"],
                    "total": ["NTOTALB", "float"],
                    "totaleuros": ["@totaleuros_albaran_prov", "float"],
                    "totaliva": [0],
                    "totalirpf": [0],
                    "totalrecargo": [0],
                    "irpf": [0],
                    "recfinanciero": [0],
                    # En estos datos ninguno esta facturado, pero el dato manda
                    "ptefactura": ["@ptefactura", "boolean"],
                    "observaciones": ["@observaciones", "string"],
                    "codgrupoivaneg": ["@codgrupoivaneg", "string", 20]
                },
                "post_sql": [
                    "INSERT INTO secuenciasejercicios (codserie, codejercicio, npedidoprov,"
                    " nalbaranprov, nfacturaprov, npresupuestocli, npedidocli, nalbarancli, nfacturacli)"
                    " SELECT DISTINCT a.codserie, a.codejercicio, 1, 1, 1, 1, 1, 1, 1"
                    " FROM albaranesprov a"
                    " WHERE NOT EXISTS (SELECT 1 FROM secuenciasejercicios s"
                    " WHERE s.codserie = a.codserie AND s.codejercicio = a.codejercicio)",
                    "UPDATE secuenciasejercicios s SET nalbaranprov = m.siguiente"
                    " FROM (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM albaranesprov GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND s.nalbaranprov < m.siguiente",
                    "UPDATE secuencias q SET valor = m.siguiente, valorout = m.siguiente"
                    " FROM secuenciasejercicios s,"
                    " (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM albaranesprov GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND q.nombre = 'nalbaranprov' AND q.id = s.id"
                    " AND COALESCE(q.valor, 0) < m.siguiente"
                ]
            },
            "lineasalbaranesprov": {
                "obligatorios": ["idalbaran"],
                "filtro": "albaran_valido",
                "documental": True,
                "file": "Albprol.dbf",
                "lookups": {
                    "alb": {
                        "file": "Albprot.dbf",
                        "key": ["NNUMALB"],
                        "on": ["NNUMALB"]
                    }
                },
                "fields": {
                    "idalbaran": ["@idalbaran_linea_albaran_prov", "integer"],
                    "referencia": ["@referencia_linea", "string", 18],
                    "descripcion": ["@descripcion_linea", "string", 100],
                    "cantidad": ["@cantidad_linea", "float"],
                    "pvpunitario": ["@pvpunitario_compra", "float"],
                    "pvpsindto": ["@pvpsindto_linea", "float"],
                    "pvptotal": ["@pvptotal_linea", "float"],
                    "dtopor": ["@dtopor_linea", "float"],
                    "dtolineal": ["@dtolineal_linea", "float"],
                    "iva": ["@iva_articulo", "float"],
                    "codimpuesto": ["@codimpuesto_articulo", "string", 10],
                    # Enlace con el pedido: NLINEA es el numero de linea del
                    # pedido, no del albaran
                    "idpedido": ["@idpedido_linea", "integer"],
                    "idlineapedido": ["@idlineapedido_linea", "integer"]
                },
                "post_sql": [
                    # Los albaranes de compra tampoco llevan iva en facturaplus
                    "UPDATE albaranesprov a SET totaliva = t.totaliva,"
                    " total = round((a.neto + t.totaliva - COALESCE(a.totalirpf, 0)"
                    " + COALESCE(a.totalrecargo, 0))::numeric, 2),"
                    " totaleuros = round((a.neto + t.totaliva - COALESCE(a.totalirpf, 0)"
                    " + COALESCE(a.totalrecargo, 0))::numeric, 2) * a.tasaconv"
                    " FROM (SELECT idalbaran, sum(cuota) AS totaliva FROM"
                    " (SELECT idalbaran, round((sum(pvptotal) * COALESCE(iva, 0) / 100)::numeric, 2) AS cuota"
                    " FROM lineasalbaranesprov GROUP BY idalbaran, iva) g"
                    " GROUP BY idalbaran) t"
                    " WHERE t.idalbaran = a.idalbaran",
                    # Un pedido esta servido porque tiene albaranes: se
                    # recalcula lo que la aplicacion hace en sirveLineaPedidoProv
                    "UPDATE lineaspedidosprov lp SET totalenalbaran = 0"
                    " WHERE NOT EXISTS (SELECT 1 FROM lineasalbaranesprov l"
                    " WHERE l.idlineapedido = lp.idlinea)",
                    "UPDATE lineaspedidosprov lp SET totalenalbaran = LEAST(s.servido, lp.cantidad)"
                    " FROM (SELECT idlineapedido, sum(cantidad) AS servido"
                    " FROM lineasalbaranesprov WHERE idlineapedido IS NOT NULL"
                    " GROUP BY idlineapedido) s"
                    " WHERE s.idlineapedido = lp.idlinea",
                    # ... y lo que hace obtenerEstadoPedidoProv con el estado
                    "UPDATE pedidosprov p SET servido = e.estado,"
                    " editable = (e.estado <> 'Sí')"
                    " FROM (SELECT idpedido, CASE"
                    " WHEN sum(CASE WHEN cantidad > totalenalbaran AND totalenalbaran <> 0"
                    " THEN 1 ELSE 0 END) > 0 THEN 'Parcial'"
                    " WHEN sum(CASE WHEN cantidad <= totalenalbaran THEN 1 ELSE 0 END) = 0"
                    " AND sum(CASE WHEN COALESCE(cerrada, false) THEN 1 ELSE 0 END) = 0 THEN 'No'"
                    " WHEN sum(CASE WHEN cantidad <= totalenalbaran THEN 1 ELSE 0 END)"
                    " >= count(*) - sum(CASE WHEN COALESCE(cerrada, false) THEN 1 ELSE 0 END)"
                    " THEN 'Sí' ELSE 'Parcial' END AS estado"
                    " FROM lineaspedidosprov WHERE cantidad <> 0 GROUP BY idpedido) e"
                    " WHERE e.idpedido = p.idpedido"
                ]
            },
            # Facturas de proveedor. En esta copia de facturaplus los cuatro
            # ficheros vienen vacios, pero el esquema queda listo para otros
            # ejercicios o clientes.
            "facturasprov": {
                "filtro": "factura_valida",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "clave": "codigo",
                    "id": "idfactura",
                    "cache": "_cache_facturas_prov",
                    "borrar_hijas": [
                        "DELETE FROM pagosdevolprov WHERE idrecibo IN"
                        " (SELECT idrecibo FROM recibosprov WHERE idfactura = %(id)s)",
                        "DELETE FROM recibosprov WHERE idfactura = %(id)s",
                        "DELETE FROM lineasivafactprov WHERE idfactura = %(id)s",
                        "DELETE FROM lineasfacturasprov WHERE idfactura = %(id)s",
                    ],
                    "reasignar": [
                        "UPDATE albaranesprov SET idfactura = %(nuevo)s WHERE idfactura = %(viejo)s",
                    ],
                },
                "file": "Facprot.dbf",
                "lookups": {
                    "pro": {
                        "file": "Proveedo.dbf",
                        "key": ["CCODPRO"],
                        "on": ["CCODPRO"]
                    },
                    "base": {
                        "file": "Facprob.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "codigo": ["@codigo_factura", "string", 12],
                    "numero": ["NNUMFAC", "string", 12],
                    "codserie": ["CSERIE", "string", 2],
                    "codejercicio": ["@ejercicio_factura", "string", 4],
                    "fecha": ["DFECFAC", "date"],
                    "hora": ["@hora", "string", 8],
                    "fechaalta": ["DFECFAC", "date"],
                    "codproveedor": ["CCODPRO", "string", 6],
                    "nombre": ["@nombre_proveedor", "string", 100],
                    "cifnif": ["@cifnif_proveedor", "string", 20],
                    # Numero de factura que le da el proveedor
                    "numproveedor": ["CSUFAC", "string", 12],
                    "codpago": ["CCODPAGO", "string", 10],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "codalmacen": ["@codalmacen", "string", 4],
                    "neto": ["NTOTNETO", "float"],
                    "totaliva": ["NTOTALIVA", "float"],
                    "totalrecargo": ["NTOTALREC", "float"],
                    "irpf": ["NIRPF", "float"],
                    "totalirpf": ["NTOTIRPF", "float"],
                    "recfinanciero": ["@recfinanciero_factura", "float"],
                    "total": ["NTOTFAC", "float"],
                    "totaleuros": ["@totaleuros_factura", "float"],
                    "observaciones": ["@observaciones", "string"],
                    "codgrupoivaneg": ["@codgrupoivaneg", "string", 20],
                    "deabono": ["@deabono_factura", "boolean"],
                    "automatica": ["@automatica_factura", "boolean"],
                    # La contabilidad de los ejercicios migrados esta en
                    # facturaplus
                    "nogenerarasiento": [True],
                    "editable": [True],
                    "excluir303": [False],
                    "manual340": [False],
                    "servicios": [False],
                    "criteriocaja": [False],
                    "clavemodelo349": ["Auto"],
                    "desglose340": [1],
                    "tratamientoivaimport": ["Total"]
                },
                "post_sql": [
                    "INSERT INTO secuenciasejercicios (codserie, codejercicio, npedidoprov,"
                    " nalbaranprov, nfacturaprov, npresupuestocli, npedidocli, nalbarancli, nfacturacli)"
                    " SELECT DISTINCT f.codserie, f.codejercicio, 1, 1, 1, 1, 1, 1, 1"
                    " FROM facturasprov f"
                    " WHERE NOT EXISTS (SELECT 1 FROM secuenciasejercicios s"
                    " WHERE s.codserie = f.codserie AND s.codejercicio = f.codejercicio)",
                    "UPDATE secuenciasejercicios s SET nfacturaprov = m.siguiente"
                    " FROM (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM facturasprov GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND s.nfacturaprov < m.siguiente",
                    "UPDATE secuencias q SET valor = m.siguiente, valorout = m.siguiente"
                    " FROM secuenciasejercicios s,"
                    " (SELECT codserie, codejercicio, MAX(numero::int) + 1 AS siguiente"
                    " FROM facturasprov GROUP BY 1, 2) m"
                    " WHERE s.codserie = m.codserie AND s.codejercicio = m.codejercicio"
                    " AND q.nombre = 'nfacturaprov' AND q.id = s.id"
                    " AND COALESCE(q.valor, 0) < m.siguiente"
                ]
            },
            "lineasfacturasprov": {
                "obligatorios": ["idfactura"],
                "filtro": "factura_valida",
                "documental": True,
                "file": "Facprol.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facprot.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    },
                    "base": {
                        "file": "Facprob.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "idfactura": ["@idfactura_prov", "integer"],
                    # El albaran de compra del que sale la linea
                    "idalbaran": ["@idalbaran_linea_prov", "integer"],
                    "referencia": ["@referencia_linea", "string", 18],
                    "descripcion": ["@descripcion_linea", "string", 100],
                    "cantidad": ["@cantidad_linea", "float"],
                    "pvpunitario": ["@pvpunitario_linea", "float"],
                    "pvpsindto": ["@pvpsindto_linea", "float"],
                    "pvptotal": ["@pvptotal_linea", "float"],
                    "dtopor": ["@dtopor_linea", "float"],
                    "dtolineal": ["@dtolineal_linea", "float"],
                    "iva": ["@iva_linea", "float"],
                    "codimpuesto": ["@codimpuesto", "string", 10],
                    "recargo": ["@recargo_linea", "float"],
                    "irpf": [0]
                }
            },
            # Desglose de iva de la factura de proveedor
            "lineasivafactprov": {
                "obligatorios": ["idfactura"],
                "filtro": "factura_valida",
                "documental": True,
                "file": "Facprob.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facprot.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "idfactura": ["@idfactura_prov", "integer"],
                    "iva": ["NIVA", "float"],
                    "recargo": ["NREC", "float"],
                    "neto": ["NBASE", "float"],
                    "totaliva": ["NIMPIVA", "float"],
                    "totalrecargo": ["NIMPREC", "float"],
                    "totallinea": ["@totallinea_iva", "float"],
                    "codimpuesto": ["@codimpuesto", "string", 10]
                }
            },
            # Recibos de proveedor (vencimientos de las facturas de compra).
            # En esta copia el fichero viene vacio.
            "recibosprov": {
                "filtro": "factura_valida",
                # Tabla de documentos: no se vacia salvo que se pida al lanzar
                "documental": True,
                "reemplazo": {
                    "clave": "codigo",
                    "id": "idrecibo",
                    "cache": "_cache_recibos_prov",
                    "borrar_hijas": [
                        "DELETE FROM pagosdevolprov WHERE idrecibo = %(id)s",
                    ],
                },
                "file": "Recibosp.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facprot.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    },
                    "pro": {
                        "file": "Proveedo.dbf",
                        "key": ["CCODPRO"],
                        "on": ["CCODPRO"]
                    }
                },
                "fields": {
                    "idfactura": ["@idfactura_prov", "integer"],
                    "codigo": ["@codigo_recibo", "string", 20],
                    "numero": ["CCONTADOR", "integer"],
                    "fecha": ["DFECEXPED", "date"],
                    "fechav": ["DFECVCTO", "date"],
                    "importe": ["NIMPORTE", "float"],
                    "importeeuros": ["@importeeuros_recibo", "float"],
                    # Facturaplus no guarda la fecha de pago
                    "estado": ["@estado_recibo", "string", 20],
                    "coddivisa": ["CCODDIV", "string", 3],
                    "codproveedor": ["CCODPRO", "string", 6],
                    "nombreproveedor": ["@nombre_proveedor", "string", 100],
                    "cifnif": ["@cifnif_proveedor", "string", 20],
                    "codpago": ["fac.CCODPAGO", "string", 10],
                    "direccion": ["fac.CDIRPRO", "string", 100],
                    "codpostal": ["fac.CPTLPRO", "string", 10],
                    "ciudad": ["fac.CPOBPRO", "string", 100],
                    "provincia": ["fac.CCODPROV", "string", 100],
                    "codpais": ["@codpais", "string", 2],
                    "idempresa": ["@idempresa", "integer"],
                    "idremesa": [0]
                },
                "post_sql": [
                    # La factura de proveedor con algun recibo pagado
                    # tampoco es editable
                    "UPDATE facturasprov f SET editable = false"
                    " WHERE EXISTS (SELECT 1 FROM recibosprov r"
                    " WHERE r.idfactura = f.idfactura AND r.estado = 'Pagado')"
                ]
            },
            # Pagos de los recibos de proveedor, que cuelgan del recibo.
            # En esta copia el fichero viene vacio.
            "pagosdevolprov": {
                "obligatorios": ["idrecibo"],
                "filtro": "factura_valida",
                "documental": True,
                "file": "Pagdevp.dbf",
                "lookups": {
                    "fac": {
                        "file": "Facprot.dbf",
                        "key": ["CSERIE", "NNUMFAC"],
                        "on": ["CSERIE", "NNUMFAC"]
                    }
                },
                "fields": {
                    "idrecibo": ["@idrecibo_pago_prov", "integer"],
                    "fecha": ["DFECHA", "date"],
                    "tipo": ["@tipo_pagodevol", "string", 20],
                    "tasaconv": ["@tasaconv_documento", "float"],
                    "codsubcuenta": ["CSCTAPAGO", "string", 15],
                    "descripcion": ["Pago importado de FacturaPlus"],
                    "editable": [True],
                    "nogenerarasiento": [True]
                },
                "post_sql": [
                    # La fecha de pago del recibo sale de su apunte
                    "UPDATE recibosprov r SET fechapago = p.fecha"
                    " FROM pagosdevolprov p"
                    " WHERE p.idrecibo = r.idrecibo AND p.tipo = 'Pago'"
                ]
            },
            # Existencias. Va detras de las compras porque el pendiente de
            # recibir sale de los pedidos a proveedor.
            "stocks": {
                "file": "Stocks.dbf",
                "filtro": "stock_con_articulo",
                "lookups": {
                    "art": {
                        "file": "Articulo.dbf",
                        "key": ["CREF"],
                        "on": ["CREF"]
                    }
                },
                "fields": {
                    "codalmacen": ["@codalmacen", "string", 4],
                    "referencia": ["CREF", "string", 18],
                    "nombre": ["@nombre_almacen", "string", 100],
                    "cantidad": ["NSTOCK", "float"],
                    "disponible": ["@disponible_stock", "float"],
                    "reservada": [0],
                    "pterecibir": [0],
                    "necesidad": [0],
                    "cantidadultreg": [0],
                    "stockmin": ["art.NSTOCKMIN", "float"],
                    "stockmax": ["art.NSTOCKMAX", "float"],
                    "fechaalta": ["@fecha_alta", "date"],
                    "horaalta": ["@hora", "string", 8]
                },
                "post_sql": [
                    # Al recargar stocks, las regularizaciones de una carga
                    # anterior se quedan sin su fila de stock: son basura
                    "DELETE FROM lineasregstocks WHERE NOT EXISTS"
                    " (SELECT 1 FROM stocks s WHERE s.idstock = lineasregstocks.idstock)",
                    # Pendiente de recibir de los pedidos a proveedor, mismo
                    # calculo que actualizarStockPteRecibir de flfactalma.qs
                    "UPDATE stocks SET pterecibir = 0",
                    "UPDATE stocks s SET pterecibir = t.pte"
                    " FROM (SELECT p.codalmacen, lp.referencia,"
                    " sum(lp.cantidad - lp.totalenalbaran) AS pte"
                    " FROM pedidosprov p JOIN lineaspedidosprov lp ON lp.idpedido = p.idpedido"
                    " WHERE p.servido IN ('No', 'Parcial')"
                    " AND COALESCE(lp.cerrada, false) = false"
                    " AND lp.cantidad > lp.totalenalbaran"
                    " GROUP BY 1, 2) t"
                    " WHERE t.codalmacen = s.codalmacen AND t.referencia = s.referencia",
                    "UPDATE stocks SET necesidad ="
                    " GREATEST(0, stockmin - (disponible + pterecibir))",
                    # Una regularizacion por articulo con el stock inicial,
                    # de donde salen los datos de ultima regularizacion
                    "INSERT INTO lineasregstocks (idstock, fecha, hora, cantidadini,"
                    " cantidadfin, referencia, motivo)"
                    " SELECT idstock, COALESCE(fechaalta, CURRENT_DATE),"
                    " COALESCE(horaalta, TIME '00:00:00'), 0, cantidad, referencia,"
                    " 'Stock inicial importado de FacturaPlus'"
                    " FROM stocks WHERE cantidad <> 0",
                    "UPDATE stocks SET cantidadultreg = cantidad,"
                    " fechaultreg = COALESCE(fechaalta, CURRENT_DATE),"
                    " horaultreg = COALESCE(horaalta, TIME '00:00:00')"
                    " WHERE cantidad <> 0",
                    # Stock fisico del articulo (suma de todos los almacenes)
                    "UPDATE articulos a SET stockfis ="
                    " (SELECT COALESCE(SUM(s.cantidad), 0) FROM stocks s"
                    " WHERE s.referencia = a.referencia)"
                ]
            },
            # Enlace albaran -> factura, equivalente al UPDATE que hace
            # masteralbaranescli.qs al facturar un albaran
            "albaranescli_factura": {
                "filtro": "albaran_valido",
                "file": "Albclit.dbf",
                "table": "albaranescli",
                "key": ["codigo"],
                "fields": {
                    "codigo": ["@codigo_albaran", "string", 12],
                    "idfactura": ["@idfactura_albaran", "integer"]
                }
            },
            # Enlace albaran de compra -> factura de proveedor
            "albaranesprov_factura": {
                "filtro": "albaran_valido",
                "file": "Albprot.dbf",
                "table": "albaranesprov",
                "key": ["codigo"],
                "fields": {
                    "codigo": ["@codigo_albaran_prov", "string", 12],
                    "idfactura": ["@idfactura_albaran_prov", "integer"]
                }
            },
            "facturasprov_rectificativa": {
                "filtro": "factura_valida",
                "file": "Facprot.dbf",
                "table": "facturasprov",
                "key": ["codigo"],
                "fields": {
                    "codigo": ["@codigo_factura", "string", 12],
                    "idfacturarect": ["@idfacturarect_prov", "integer"],
                    "codigorect": ["@codigorect", "string", 12]
                }
            },
            # Factura rectificada (solo la serie R)
            "facturascli_rectificativa": {
                "filtro": "factura_valida",
                "file": "Facclit.dbf",
                "table": "facturascli",
                "key": ["codigo"],
                "fields": {
                    "codigo": ["@codigo_factura", "string", 12],
                    "idfacturarect": ["@idfacturarect", "integer"],
                    "codigorect": ["@codigorect", "string", 12]
                }
            },
            # Actualiza sobre los clientes ya insertados desde Clientes.dbf.
            # La clave del dict es solo un nombre logico, la tabla real es "table".
            "clientes_obsfact": {
                "file": "Clientec.dbf",
                "table": "clientes",
                "key": ["codcliente"],
                "fields": {
                    "codcliente": ["CCODCLI", "string", 6],
                    "ely_observacionesfact": ["NOTAS", "string", 100],
                }
            },
            # Datos reales del almacen sobre el que ya existe en la instalacion
            "almacenes_datos": {
                "file": "Almacen.dbf",
                "table": "almacenes",
                "key": ["codalmacen"],
                "fields": {
                    "codalmacen": ["@codalmacen", "string", 4],
                    "nombre": ["CNOMBRE", "string", 100],
                    "direccion": ["CDIRECC", "string", 100],
                    "poblacion": ["CPOBLAC", "string", 100],
                    "idprovincia": ["CPROVIN", "integer"],
                    "provincia": ["CPROVIN", "string", 100],
                    "telefono": ["CTFNO", "string", 50]
                }
            },
            "articulos_comentario": {
                "file": "Artcom.dbf",
                "table": "articulos",
                "key": ["referencia"],
                "filtro": "comentario_articulo",
                "fields": {
                    "referencia": ["CREF", "string", 18],
                    "observaciones": ["CCOMENT", "string", 100]
                }
            }

        }

        # TODO: ccc clientes, prov, direprov, cuentasprov

    def cursor(self):
        if self._cursor is None:
            self._cursor = self.connection().cursor()
        return self._cursor

    def connection(self):
        if self._conn is None:
            self._conn = psycopg2.connect(**self.config_sql)
        return self._conn


USO = ("Uso: migrate.py ruta_carpeta_ficheros usuario,pass,bbdd[,host,puerto]"
       " [--borrar-documentos] [--verbose]")


def migrate():
    argumentos = sys.argv[1:]
    borrar_documentos = False
    for opcion in ["--borrar-documentos", "-b"]:
        if opcion in argumentos:
            borrar_documentos = True
            argumentos.remove(opcion)
    verbose = False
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
        print("Error: No se ha especificado el nombre del carpeta de migración o la configuración de conexión")
        print(USO)
        return

    folder = argumentos[0]
    config_conn = resolve_config_conn_postgresql(argumentos[1])
    if borrar_documentos:
        print("Se van a vaciar también las tablas de documentos")
    Migrator(folder, config_conn, borrar_documentos, verbose)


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
