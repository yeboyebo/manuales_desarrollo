# Migración genérica a Eneboo/Olula

Herramienta para traer a una base de datos PostgreSQL de Eneboo/Olula los datos de cualquier otro programa. Migra maestros, documentos de venta y compra, cobros, pagos y contabilidad.

La idea es que **solo cambie una pieza por cada programa de origen**: el adaptador. Todo lo demás se reutiliza.

```
origen (DBF) --extraer--> SQLite en bruto --adaptar--> tablas comunes --cargar--> PostgreSQL
                                 |                                                    |
                                 +---------------------comparar-----------------------+
```

| Paso | Qué hace | ¿Cambia con cada migración? |
| --- | --- | --- |
| `extraer` | Copia todas las tablas del origen a SQLite, sin tocar nada | No, si el origen son DBF |
| `adaptar` | Pasa esos datos a las tablas comunes y los valida | **Sí: un adaptador por programa** |
| `cargar` | Lleva las tablas comunes a PostgreSQL en una sola transacción | No |
| `comparar` | Compara el origen en bruto con lo cargado | **Sí: uno por programa** |

Lo particular de cada **cliente** (carpetas, códigos, excepciones) no va en el código, sino en un `.json` y unos `.csv`.

- ¿Quieres verlo funcionar? Ve a [Probarlo con el ejemplo](#probarlo-con-el-ejemplo).
- ¿El programa ya tiene adaptador? Ve a [Hacer una migración](#hacer-una-migración).
- ¿Es un programa nuevo? Mira además [Escribir un adaptador](#escribir-un-adaptador).
- ¿Es FacturaPlus y ContaPlus? [La migración de Elyplast con esta herramienta](elyplast.md).

## Ficheros

Clona el repositorio y usa la carpeta `migracion_generica`; los ficheros se necesitan unos a otros.

| Fichero | Para qué |
| --- | --- |
| [migrar.py](migrar.py) | Programa principal: es el único que se ejecuta |
| [extraer_dbf.py](extraer_dbf.py) | Lee tablas DBF (dBase, FoxPro y Visual FoxPro) |
| [esquema_comun.sql](esquema_comun.sql) | Definición de las tablas comunes, comentada |
| [validar.py](validar.py) | Comprobaciones sobre las tablas comunes |
| [cargar.py](cargar.py) | Carga en PostgreSQL |
| [adaptadores/ejemplo.py](adaptadores/ejemplo.py), [ejemplo_comparar.py](adaptadores/ejemplo_comparar.py) | Plantilla para un programa nuevo |
| [adaptadores/ctha.py](adaptadores/ctha.py), [ctha_comparar.py](adaptadores/ctha_comparar.py) | Programa CTHA/vcontha (Visual FoxPro). Es el adaptador completo: compras, cobros y contabilidad |
| [adaptadores/facturaplus.py](adaptadores/facturaplus.py), [facturaplus_comparar.py](adaptadores/facturaplus_comparar.py), [facturaplus_equivalencias.py](adaptadores/facturaplus_equivalencias.py) | FacturaPlus y ContaPlus, con una carpeta por empresa y año. El último propone los CSV de equivalencias |
| [adaptadores/util.py](adaptadores/util.py) | Funciones que comparten los adaptadores |
| [ejemplo/](https://github.com/yeboyebo/manuales_desarrollo/tree/master/migracion_generica/ejemplo) | Migración de prueba con datos inventados |

> **Este repositorio es público.** No subas nunca el `.json`, los `.csv` ni la carpeta `salida` de un cliente: contienen nombres, NIF e importes. Guárdalos en la carpeta del cliente.

## Requisitos

**En tu equipo:** Python 3.9 o posterior y `psycopg2` (`python3 -c "import psycopg2"` no debe dar error).

**En la base de datos de destino:**

- [ ] Creada, con los módulos cargados y habiendo entrado una vez en todos ellos.
- [ ] Con Verifactu instalado. Sin el campo `estado_firma` en `facturascli` la carga se detiene.
- [ ] Con la empresa y al menos un ejercicio. Los ejercicios que falten se crean copiando la configuración del más antiguo.
- [ ] Con el plan contable en al menos un ejercicio. A los que no lo tengan se les copia el del más reciente.
- [ ] Con un grupo contable de IVA de negocio (`gruposcontablesivaneg`) por cada régimen que use el origen: General, Exento, U.E., Exportaciones.
- [ ] Con las divisas que use el origen dadas de alta en `divisas`.
- [ ] Con copia de seguridad hecha (`pg_dump`).

**Trabaja primero sobre una base de pruebas**, copia de la definitiva:

```bash
createdb -T <bd_definitiva> <bd_pruebas>     # sin nadie conectado a la original
```

La conexión se indica con `--bd "dbname=... host=... user=..."`. Pon la contraseña en `~/.pgpass`, no en el comando.

## Probarlo con el ejemplo

Son 3 facturas inventadas. Usa una base de pruebas: la carga crea clientes, artículos y ejercicios.

```bash
cd migracion_generica
python3 migrar.py extraer  ejemplo/ejemplo.json
python3 migrar.py adaptar  ejemplo/ejemplo.json
python3 migrar.py cargar   ejemplo/ejemplo.json --bd "dbname=<bd_pruebas>" --simular
python3 migrar.py cargar   ejemplo/ejemplo.json --bd "dbname=<bd_pruebas>"
python3 migrar.py comparar ejemplo/ejemplo.json --bd "dbname=<bd_pruebas>"
```

`adaptar` debe acabar en `Listo para cargar`, con un aviso (cliente sin NIF) y un descarte (cliente sin código), puestos a propósito. `comparar` debe acabar en `TODO COINCIDE`.

El ejemplo supone que en destino existen el código de impuesto `GEN` (21 %) y la serie `A`. Si no, cámbialos en `ejemplo/equivalencias.csv`.

## Hacer una migración

### 1. Preparar la carpeta del cliente

Fuera de este repositorio, por ejemplo en `/home/<usuario>/clientes/<cliente>/migracion`. Pide la copia de los datos **con el programa cerrado en todos los equipos**; si es de facturación y contabilidad, las dos del mismo día.

### 2. Escribir la configuración

`cliente.json`, con rutas absolutas o relativas al propio fichero:

```json
{
  "adaptador": "ejemplo",
  "origenes": {"facturacion": "../copia/datos", "contabilidad": "../copia/conta"},
  "omitir": ["tabla_enorme_sin_interes"],
  "salida": "salida",
  "equivalencias": ["equivalencias.csv", "equivalencias_subcuentas.csv"],
  "serie_habitual_clientes": "A"
}
```

| Clave | Significado |
| --- | --- |
| `adaptador` | Nombre del fichero de `adaptadores/`, sin `.py` |
| `origenes` | Carpetas de datos. El nombre lo elige el adaptador; puede haber tantas como haga falta (una por año, por ejemplo) |
| `omitir` | Tablas que no hace falta extraer |
| `salida` | Carpeta donde se guardan los SQLite |
| `equivalencias` | Ficheros CSV del paso 4 |
| `serie_habitual_clientes` | Serie de Eneboo que se pone en la ficha de los clientes |

Un adaptador puede leer más claves propias. El de CTHA necesita también `articulos_a_excluir` (lista), `articulos_repetidos_a_mano` y `clientes_corregidos` (objetos, que pueden ir vacíos), y admite `tickets_canjeados`.

### 3. Extraer y mirar los datos

```bash
python3 migrar.py extraer /ruta/cliente.json
```

Crea un `salida/bruto_<origen>.sqlite` por carpeta. Ábrelos con DBeaver o `sqlite3` para conocer los datos. Lo que más conviene comprobar:

- ¿Se repite el número de documento dentro de una serie? ¿Y entre años?
- ¿Cuadran las cabeceras con sus líneas? ¿Y los asientos?
- ¿Hay códigos repetidos o vacíos, fechas imposibles, documentos sin cliente?
- ¿Cómo se enlazan los albaranes con las facturas, los cobros con los recibos y los asientos con las facturas?

### 4. Rellenar las equivalencias

Dicen qué código de Eneboo corresponde a cada código del origen. Son CSV separados por `;`, en UTF-8, con las columnas `tipo;origen;descripcion;destino;nota` (puede haber más; se ignoran).

| Tipo | Origen | Destino |
| --- | --- | --- |
| `serie` | `TIPO:serie`, por ejemplo `FAC:A-2024` | `series.codserie` (2 caracteres) |
| `impuesto` | Código de IVA | `impuestos.codimpuesto` |
| `forma_pago` | Forma de pago | `formaspago.codpago` |
| `almacen`, `agente`, `familia` | Su código | Su código en Eneboo |
| `banco` | Banco de la empresa | Subcuenta contable del banco |
| `subcuenta` | Subcuenta del origen | Subcuenta con los dígitos del ejercicio (normalmente 10) |

Si falta alguna, la carga se detiene y dice cuál. Los clientes, proveedores, artículos y grupos de clientes conservan su código. Las tablas largas, como las subcuentas, genéralas con un script y revísalas: lo habitual es conservar los 3 primeros dígitos y rellenar con ceros detrás.

### 5. Adaptar y validar

```bash
python3 migrar.py adaptar /ruta/cliente.json
```

Rehace `salida/comun.sqlite` desde cero y muestra dos listas:

- **Validaciones** (cuadre de facturas, líneas, asientos, enlaces, códigos repetidos…). Con un solo `ERROR` no se puede cargar.
- **Incidencias**: lo que se ha corregido, dudado o descartado. El detalle está en la tabla `incidencias`:

```sql
SELECT gravedad, tabla, id_origen, regla, detalle FROM incidencias ORDER BY 1, 2, 4;
```

Revísalas todas. Las dudas que no resuelvan los datos son **preguntas para el cliente**. Repite este paso las veces que haga falta: no toca PostgreSQL.

### 6. Simular, cargar y comparar

```bash
BD="dbname=<bd_pruebas>"
python3 migrar.py cargar   /ruta/cliente.json --bd "$BD" --simular   # lo hace todo y lo deshace
python3 migrar.py cargar   /ruta/cliente.json --bd "$BD"
python3 migrar.py comparar /ruta/cliente.json --bd "$BD"
```

- [ ] La carga acaba en `Carga confirmada`.
- [ ] Has leído los `AVISO` y los `recortado` (textos que no cabían).
- [ ] La comparación acaba en `TODO COINCIDE`.
- [ ] Has abierto en la aplicación varias facturas, recibos, fichas y asientos.
- [ ] El cliente ha revisado la base de pruebas.

### 7. Migración definitiva

1. Copia de seguridad de la base de destino.
2. Copia nueva de los datos del cliente, con el programa cerrado. A partir de aquí ya no debe usarlo.
3. Cambia las rutas en el `.json` y repite `extraer` y `adaptar`. **Mira si hay incidencias nuevas**: habrá datos que no estaban en la prueba.
4. `cargar --simular`, `cargar` y `comparar` contra la base definitiva.
5. Completa los datos de empresa, usuarios, permisos y configuración de Verifactu.

## Qué hay que saber de la carga

- **Es todo o nada.** Si algo falla, no queda nada a medias.
- **Se puede relanzar** sin duplicar: actualiza los maestros y rehace los documentos, recibos, cobros y asientos migrados. **Si alguien ha modificado o cobrado en Eneboo algo migrado, relanzar lo pierde.** No lo hagas cuando el cliente ya esté trabajando.
- **No toca los documentos ni asientos hechos en Eneboo.** Los documentos migrados se reconocen por `Nº original:` en observaciones; los asientos, por la tabla `migracion_asientos`, que crea la herramienta. Si un código migrado coincide con uno ajeno, se detiene.
- **Los maestros sí se actualizan por código.** Si en destino ya hay un cliente con ese código, se queda con los datos migrados.
- **Las facturas de cliente entran como `PRE_Verifactu`**, así que no se envían a la AEAT, y todas con `nogenerarasiento`.
- **Los códigos** son `ejercicio (4) + serie (2) + número (6)`, por ejemplo `20240A000001`.
- **Solo rellena los campos que existan** en destino, porque cambian según las extensiones instaladas.

### Qué no carga todavía

| Dato | Situación |
| --- | --- |
| Existencias | Hay tabla común (`stocks`), pero `cargar.py` no la lee |
| Precios especiales por cliente, zonas, agencias de transporte, comentarios | Sin tabla común |
| Presupuestos de proveedor | Eneboo no tiene ese documento |
| Remesas | Los recibos entran sin remesa |
| Cobros parciales de un recibo | Eneboo cobra el recibo entero: varios apuntes quedan en uno |
| Importe en otra divisa en los asientos | Los apuntes se cargan en euros |

## Escribir un adaptador

1. Copia `adaptadores/ejemplo.py` como `adaptadores/<programa>.py`, y `ejemplo_comparar.py` como `<programa>_comparar.py`.
2. Escribe un documento de correspondencias: qué tabla y campo del origen alimenta cada tabla común. Los campos están comentados en [esquema_comun.sql](esquema_comun.sql).
3. Prográmalo por partes, validando cada una: configuración, clientes y proveedores, artículos, ventas, compras, recibos y pagos, contabilidad. La carga funciona aunque falten partes.
4. Escribe el comparador a la vez.

La clase `Adaptador` recibe los SQLite en bruto (`origenes`), la base común y la configuración, y su método `ejecutar()` rellena las tablas. Reglas que evitan problemas:

- **Usa los códigos del origen.** La traducción se hace al cargar, con las equivalencias.
- **No recalcules los totales.** Copia los del origen y deja que la validación avise si no cuadran.
- **El número no puede repetirse dentro de una serie.** Si el programa vuelve a empezar cada año, incluye el año en la serie (`A-2024`, `A-2025`) y lleva todas a la misma serie de Eneboo con las equivalencias.
- **Todo lo que descartes o corrijas, a `incidencia()`.** Usa `error` solo si debe impedir la carga.
- **Ningún nombre ni código de un cliente en el código**: van en el `.json`.
- **No te fíes de los enlaces del origen.** Antes de dar por bueno un número de asiento, comprueba que el tercero y el importe coinciden.
- **El comparador lee el origen en bruto, nunca las tablas comunes.** Si las usara, daría por buenos los errores del adaptador.

Tipos de documento: `PRC` presupuesto, `PEC` pedido, `ALC` albarán, `FAC` factura y `TIC` ticket de cliente; `PEP` pedido, `ALP` albarán y `FAP` factura de proveedor.

**Si el origen no son DBF** (SQL Server, Access, Excel…), sustituye el paso `extraer` por cualquier script que deje un `salida/bruto_<origen>.sqlite` por cada nombre de `origenes`. El resto funciona igual.

## Problemas frecuentes

| Mensaje | Causa | Qué hacer |
| --- | --- | --- |
| `NO CARGAR: N errores` | Alguna validación no pasa | Corrige el adaptador, la configuración o el dato, y repite `adaptar` |
| `Falta la equivalencia serie: 'FAC:X'` | Código del origen sin traducir | Añádelo al CSV y repite `adaptar`: las equivalencias se leen ahí, no al cargar |
| `hay N documentos con el mismo código que no vienen de una migración o ya se firmaron` | Ya hay documentos propios con esos códigos | Usa otra serie de destino. No borres facturas firmadas |
| `hay N asientos con el mismo número que no vienen de una migración` | Se han hecho asientos en ese ejercicio antes de migrar | Decide con el cliente cuáles son los buenos |
| `La base no tiene plan contable en ningún ejercicio` | Falta crear el plan | Créalo en Eneboo antes de cargar |
| `facturascli no tiene estado_firma` | Falta la extensión de Verifactu | Instálala antes de cargar |
| `KeyError: 'U.E.'` (u otro régimen) al cargar | No hay grupo de IVA de negocio para ese régimen | Créalo en `gruposcontablesivaneg` |
| `AVISO cuenta con saldo que no recoge ningún balance` | Esa cuenta no está en `co_cuentascb` | Consúltalo con quien lleve la contabilidad: renumerarla o añadirla al balance |
| `No existe …: falta ejecutar el paso anterior` | Pasos en desorden | Lánzalos en orden: `extraer`, `adaptar`, `cargar`, `comparar` |
