-- Tablas comunes de migración (SQLite).
-- Las rellena el adaptador de cada programa; el cargador a PostgreSQL solo lee estas tablas.
-- Convenciones:
--   * Los códigos son los del ORIGEN, sin espacios. La traducción a eneboo se hace con "equivalencias".
--   * Fechas AAAA-MM-DD. Importes en la divisa del documento. Porcentajes: 21 = 21 %.
--   * id_origen identifica el registro de partida, para poder rastrear cualquier fila.
--   * Las cabeceras traen los totales DEL ORIGEN: no se recalculan, se comparan.
PRAGMA foreign_keys = ON;

CREATE TABLE lote (                       -- de dónde sale esta carga
  clave TEXT PRIMARY KEY, valor TEXT);    -- programa, carpeta, fecha_copia, adaptador, generado_en
CREATE TABLE equivalencias (
  tipo TEXT NOT NULL, origen TEXT NOT NULL, destino TEXT, descripcion TEXT, nota TEXT,
  PRIMARY KEY (tipo, origen));
CREATE TABLE incidencias (                -- todo lo descartado o dudoso queda aquí
  tabla TEXT NOT NULL, id_origen TEXT, regla TEXT NOT NULL,
  gravedad TEXT NOT NULL CHECK (gravedad IN ('error','aviso','descartado')), detalle TEXT);

-- MAESTROS
CREATE TABLE ejercicios (codejercicio TEXT PRIMARY KEY, fecha_inicio TEXT NOT NULL, fecha_fin TEXT NOT NULL, cerrado INTEGER NOT NULL DEFAULT 0);
CREATE TABLE series (codserie TEXT NOT NULL, tipo_doc TEXT NOT NULL, descripcion TEXT, rectificativa INTEGER NOT NULL DEFAULT 0, simplificada INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (tipo_doc, codserie));
CREATE TABLE impuestos (codimpuesto TEXT PRIMARY KEY, iva REAL NOT NULL, recargo REAL NOT NULL DEFAULT 0);
CREATE TABLE almacenes (codalmacen TEXT PRIMARY KEY, nombre TEXT NOT NULL);
CREATE TABLE agentes (codagente TEXT PRIMARY KEY, nombre TEXT NOT NULL, porcomision REAL);
CREATE TABLE grupos_clientes (codgrupo TEXT PRIMARY KEY, nombre TEXT NOT NULL);
CREATE TABLE formas_pago (codpago TEXT PRIMARY KEY, descripcion TEXT NOT NULL, domiciliado INTEGER NOT NULL DEFAULT 0, pagado INTEGER NOT NULL DEFAULT 0);
CREATE TABLE formas_pago_plazos (codpago TEXT NOT NULL REFERENCES formas_pago, orden INTEGER NOT NULL, dias INTEGER NOT NULL, porcentaje REAL NOT NULL, PRIMARY KEY (codpago, orden));
CREATE TABLE bancos_empresa (codbanco TEXT PRIMARY KEY, nombre TEXT NOT NULL, iban TEXT, codsubcuenta TEXT);
CREATE TABLE familias (codfamilia TEXT PRIMARY KEY, descripcion TEXT NOT NULL, codpadre TEXT);

CREATE TABLE terceros (                   -- clientes y proveedores, misma estructura
  tipo TEXT NOT NULL CHECK (tipo IN ('C','P')), codigo TEXT NOT NULL,
  nombre TEXT NOT NULL, nombre_comercial TEXT, nif TEXT, tipo_nif TEXT, telefono1 TEXT, telefono2 TEXT, fax TEXT,
  email TEXT, web TEXT, contacto TEXT, codpago TEXT REFERENCES formas_pago, codagente TEXT REFERENCES agentes,
  codgrupo TEXT, regimen_iva TEXT NOT NULL DEFAULT 'General' CHECK (regimen_iva IN ('General','Exento','U.E.','Exportaciones')),
  recargo INTEGER NOT NULL DEFAULT 0, codsubcuenta TEXT, observaciones TEXT, baja INTEGER NOT NULL DEFAULT 0,
  fecha_alta TEXT, id_origen TEXT NOT NULL, PRIMARY KEY (tipo, codigo));
CREATE TABLE terceros_direcciones (
  tipo TEXT NOT NULL, codigo TEXT NOT NULL, orden INTEGER NOT NULL, descripcion TEXT, direccion TEXT NOT NULL,
  codpostal TEXT, ciudad TEXT, provincia TEXT, codpais TEXT, facturacion INTEGER NOT NULL DEFAULT 0, envio INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (tipo, codigo, orden), FOREIGN KEY (tipo, codigo) REFERENCES terceros);
CREATE TABLE terceros_bancos (
  tipo TEXT NOT NULL, codigo TEXT NOT NULL, orden INTEGER NOT NULL, iban TEXT NOT NULL, bic TEXT,
  PRIMARY KEY (tipo, codigo, orden), FOREIGN KEY (tipo, codigo) REFERENCES terceros);

CREATE TABLE articulos (
  referencia TEXT PRIMARY KEY, descripcion TEXT NOT NULL, codfamilia TEXT REFERENCES familias, codimpuesto TEXT REFERENCES impuestos,
  pvp REAL, coste REAL, controla_stock INTEGER NOT NULL DEFAULT 1, baja INTEGER NOT NULL DEFAULT 0, fecha_alta TEXT, id_origen TEXT NOT NULL);
CREATE TABLE articulos_codbarras (referencia TEXT NOT NULL REFERENCES articulos, codbarras TEXT NOT NULL, principal INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (referencia, codbarras));
CREATE TABLE articulos_proveedor (
  referencia TEXT NOT NULL REFERENCES articulos, codproveedor TEXT NOT NULL, ref_proveedor TEXT, coste REAL, dto REAL,
  principal INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (referencia, codproveedor));
CREATE TABLE stocks (referencia TEXT NOT NULL REFERENCES articulos, codalmacen TEXT NOT NULL REFERENCES almacenes, cantidad REAL NOT NULL, fecha TEXT, PRIMARY KEY (referencia, codalmacen));

-- DOCUMENTOS: una sola pareja cabecera/líneas para los nueve tipos
CREATE TABLE documentos (
  tipo_doc TEXT NOT NULL CHECK (tipo_doc IN ('PRC','PEC','ALC','FAC','TIC','PRP','PEP','ALP','FAP')),
  codserie TEXT NOT NULL, numero INTEGER NOT NULL, codejercicio TEXT NOT NULL REFERENCES ejercicios,
  numero_origen TEXT NOT NULL,            -- tal como se imprimió: FC26-538
  fecha TEXT NOT NULL, fecha_operacion TEXT, hora TEXT, codtercero TEXT NOT NULL, numero_tercero TEXT, -- nº de factura del proveedor
  nombre TEXT NOT NULL, nif TEXT, direccion TEXT, codpostal TEXT, ciudad TEXT, provincia TEXT, codpais TEXT,
  codpago TEXT REFERENCES formas_pago, codagente TEXT, codalmacen TEXT, regimen_iva TEXT NOT NULL DEFAULT 'General',
  coddivisa TEXT NOT NULL DEFAULT 'EUR', tasaconv REAL NOT NULL DEFAULT 1,
  rectificativa INTEGER NOT NULL DEFAULT 0, dto_global REAL NOT NULL DEFAULT 0, neto REAL NOT NULL, total_iva REAL NOT NULL, total_recargo REAL NOT NULL DEFAULT 0,
  irpf REAL NOT NULL DEFAULT 0, total_irpf REAL NOT NULL DEFAULT 0, total REAL NOT NULL,
  rect_serie TEXT, rect_numero INTEGER,   -- factura que rectifica
  cerrado INTEGER NOT NULL DEFAULT 0,     -- 1 pasó en parte al documento siguiente, 2 entero (aunque no se sepa a cuál)
  factura_serie TEXT, factura_numero INTEGER, -- albaranes: factura en la que está, si sus líneas no lo dicen
  asiento_ejercicio TEXT, asiento_numero INTEGER, observaciones TEXT, id_origen TEXT NOT NULL,
  PRIMARY KEY (tipo_doc, codserie, numero));
CREATE TABLE documentos_lineas (
  tipo_doc TEXT NOT NULL, codserie TEXT NOT NULL, numero INTEGER NOT NULL, linea INTEGER NOT NULL,
  referencia TEXT,                        -- NULL si no existe en articulos; se conserva la descripción
  descripcion TEXT NOT NULL, cantidad REAL NOT NULL, precio REAL NOT NULL, dto REAL NOT NULL DEFAULT 0,
  dto_importe REAL NOT NULL DEFAULT 0,    -- parte del descuento global y redondeo
  importe REAL NOT NULL,                  -- SIN IVA, con todos los descuentos: suma = neto de la cabecera
  codimpuesto TEXT, iva REAL NOT NULL, recargo REAL NOT NULL DEFAULT 0,
  origen_tipo TEXT, origen_serie TEXT, origen_numero INTEGER, origen_linea INTEGER, id_origen TEXT NOT NULL,
  PRIMARY KEY (tipo_doc, codserie, numero, linea), FOREIGN KEY (tipo_doc, codserie, numero) REFERENCES documentos);
CREATE TABLE documentos_iva (
  tipo_doc TEXT NOT NULL, codserie TEXT NOT NULL, numero INTEGER NOT NULL, iva REAL NOT NULL, recargo REAL NOT NULL DEFAULT 0,
  base REAL NOT NULL, cuota REAL NOT NULL, cuota_recargo REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (tipo_doc, codserie, numero, iva, recargo), FOREIGN KEY (tipo_doc, codserie, numero) REFERENCES documentos);

-- COBROS Y PAGOS
CREATE TABLE recibos (
  tipo_doc TEXT NOT NULL, codserie TEXT NOT NULL, numero INTEGER NOT NULL, orden INTEGER NOT NULL, fecha TEXT NOT NULL,
  vencimiento TEXT NOT NULL, importe REAL NOT NULL, pendiente REAL NOT NULL, ccc TEXT, id_origen TEXT NOT NULL,
  PRIMARY KEY (tipo_doc, codserie, numero, orden), FOREIGN KEY (tipo_doc, codserie, numero) REFERENCES documentos);
CREATE TABLE recibos_pagos (
  tipo_doc TEXT NOT NULL, codserie TEXT NOT NULL, numero INTEGER NOT NULL, orden INTEGER NOT NULL, pago INTEGER NOT NULL,
  fecha TEXT NOT NULL, importe REAL NOT NULL, devolucion INTEGER NOT NULL DEFAULT 0, concepto TEXT, codbanco TEXT,
  asiento_ejercicio TEXT, asiento_numero INTEGER, id_origen TEXT NOT NULL,
  PRIMARY KEY (tipo_doc, codserie, numero, orden, pago), FOREIGN KEY (tipo_doc, codserie, numero, orden) REFERENCES recibos);

-- CONTABILIDAD
CREATE TABLE cuentas (codcuenta TEXT PRIMARY KEY, descripcion TEXT NOT NULL);
CREATE TABLE subcuentas (codsubcuenta TEXT PRIMARY KEY, descripcion TEXT NOT NULL, codcuenta TEXT NOT NULL REFERENCES cuentas, nif TEXT,
  iva REAL NOT NULL DEFAULT 0);            -- tipo de IVA de las subcuentas 472 y 477
CREATE TABLE asientos (
  codejercicio TEXT NOT NULL REFERENCES ejercicios, numero INTEGER NOT NULL, fecha TEXT NOT NULL, concepto TEXT,
  tipo TEXT NOT NULL DEFAULT 'normal' CHECK (tipo IN ('normal','apertura','regularizacion','cierre')), PRIMARY KEY (codejercicio, numero));
CREATE TABLE partidas (
  codejercicio TEXT NOT NULL, asiento INTEGER NOT NULL, orden INTEGER NOT NULL, codsubcuenta TEXT NOT NULL REFERENCES subcuentas,
  concepto TEXT, debe REAL NOT NULL DEFAULT 0, haber REAL NOT NULL DEFAULT 0, contrapartida TEXT,
  libro TEXT, documento TEXT, nif TEXT, base REAL, iva REAL,   -- solo en las partidas de IVA que están en un libro
  id_origen TEXT NOT NULL,
  PRIMARY KEY (codejercicio, asiento, orden), FOREIGN KEY (codejercicio, asiento) REFERENCES asientos);
CREATE TABLE registro_iva (              -- libro de IVA; enlaza contabilidad con facturas
  codejercicio TEXT NOT NULL, libro TEXT NOT NULL CHECK (libro IN ('emitidas','recibidas')), orden INTEGER NOT NULL, linea INTEGER NOT NULL,
  asiento INTEGER NOT NULL, fecha TEXT NOT NULL, factura TEXT NOT NULL, codsubcuenta TEXT NOT NULL REFERENCES subcuentas, nif TEXT, nombre TEXT,
  base REAL NOT NULL, iva REAL NOT NULL, cuota REAL NOT NULL, recargo REAL NOT NULL DEFAULT 0, cuota_recargo REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (codejercicio, libro, orden, linea));
