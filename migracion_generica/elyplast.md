# La migración de Elyplast con la herramienta genérica

Cómo se hace con la [herramienta genérica](index.md) la migración que se hizo con [`migrate.py` y `migrate_conta.py`](../migracion_elyplast/index.md).

> **Estado:** hecha entera en una base de pruebas, con las 46 carpetas. La comparación con el origen da `TODO COINCIDE`. No se ha revisado abriendo la aplicación.
>
> **No relances la migración sobre la base real de Elyplast.** Ya se trabaja en ella y tiene facturas firmadas. Esto sirve para probar en una base aparte y, sobre todo, para el próximo cliente con FacturaPlus.

## Qué cambia

| | Scripts de Elyplast | Herramienta genérica |
| --- | --- | --- |
| Ejecuciones | 46: una por carpeta, de la más antigua a la más reciente | 1 por paso, con las 46 carpetas en el `.json` |
| Si falla a la mitad | Quedan cargadas las carpetas anteriores | No queda nada: es una sola transacción |
| Maestros | Se recargan 19 veces y gana la última | El adaptador se queda con la ficha más reciente |
| Comprobaciones | Revisar los logs y lanzar consultas | `adaptar` valida antes de cargar y `comparar` revisa después |
| Lo dudoso | En el resumen de cada log | En la tabla `incidencias` |
| Otro cliente con FacturaPlus | Copiar los scripts y retocarlos | Otro `.json` y otros `.csv` |

## Qué está hecho y qué falta

| Pieza | Estado |
| --- | --- |
| Extraer | Hecho. Las 46 carpetas salen sin errores |
| Configuración | Hecha: se genera con el script de abajo |
| Equivalencias | Hechas: las propone `adaptadores/facturaplus_equivalencias.py` y se repasan a mano |
| `adaptadores/facturaplus.py` | Hecho: ventas, compras, cobros y contabilidad |
| `adaptadores/facturaplus_comparar.py` | Hecho |
| Cargar | Hecho, salvo lo indicado en [Ampliar el cargador](#5-ampliar-el-cargador) |

Elyplast no tiene facturas ni recibos de proveedor en FacturaPlus: esa parte del adaptador está escrita, pero **sin probar con datos**.

## 1. Configuración

Este script crea `elyplast.json` con las 19 carpetas de FacturaPlus y las 27 de ContaPlus. Ejecútalo en la carpeta de trabajo del cliente, fuera del repositorio:

```python
import json
copias = '/home/pozuelo/clientes/elyplast/facturaplus/Copias'
conta = {1999: 'EMP02', 2000: 'EMP04', 2001: 'EMP05', 2002: 'EMP06', 2003: 'EMP08', 2004: 'EMP10', 2005: 'EMP12',
         **{a: f'EMP{a - 1993}' for a in range(2006, 2013)}, **{a: f'Emp{a - 1993}' for a in range(2013, 2026)}}
origenes = {f'fac_{n:02d}': f'{copias}/copiaFactu/GES2012_/DBF{n:02d}' for n in range(1, 20)}
origenes.update({f'con_{a}': f'{copias}/copiaConta/CON2012/{c}' for a, c in conta.items()})
json.dump({'adaptador': 'facturaplus', 'origenes': origenes, 'omitir': [], 'salida': 'salida',
           'equivalencias': ['equivalencias_elyplast.csv', 'equivalencias_subcuentas.csv'], 'serie_habitual_clientes': 'A'},
          open('elyplast.json', 'w'), indent=2)
```

Las carpetas de otras empresas (`EMP01`, `EMP03`, `EMP07`, `EMP09`, `EMP11`, `EMP98` y `EMP99`) no se incluyen, y así no hay que comprobarlo en el código.

```bash
python3 migrar.py extraer elyplast.json
```

Deja 46 ficheros: `salida/bruto_fac_01.sqlite` … `bruto_con_2025.sqlite`.

## 2. Equivalencias

```bash
python3 -m adaptadores.facturaplus_equivalencias <ruta>/elyplast.json     # desde la carpeta de migrar.py
```

Crea los dos CSV que nombra el `.json`: el primero con series, impuestos, almacenes, formas de pago y demás, y el segundo con las subcuentas. Si ya existen no los toca. **Repásalos a mano**, sobre todo `almacen`, `impuesto` y `pais`: un país sin identificar se queda vacío y se toma como España.

| Tipo | Regla |
| --- | --- |
| `serie` | Una línea por tipo, serie y año: `FAC:A-1999` → `A`, `ALC:A-1999` → `A`… |
| `subcuenta` | De 7 a 10 dígitos, con los ceros detrás de la cuenta: `4300116` → `4300000116` |
| `impuesto` | Los tipos de IVA antiguos (16 %, 18 %…) también necesitan código en Eneboo: se proponen como `IVA16`, `IVA18`… |
| `forma_pago`, `almacen`, `agente`, `familia`, `banco` | De `Fpago`, `Almacen`, `Agentes`, `Familias` y `Cta_rem` |

## 3. El adaptador

`adaptadores/facturaplus.py` recorre las carpetas de `origenes`: las que empiezan por `fac_` y las que empiezan por `con_`.

### De dónde sale cada tabla común

| Tablas comunes | FacturaPlus / ContaPlus |
| --- | --- |
| `terceros`, `terceros_direcciones`, `terceros_bancos` | `Clientes`, `Dircli`, `BancosCl`, `Proveedo` |
| `articulos`, `articulos_proveedor`, `familias` | `Articulo`, `Precprov`, `Familias` |
| `formas_pago`, `formas_pago_plazos` | `Fpago` |
| `agentes`, `grupos_clientes`, `almacenes`, `bancos_empresa` | `Agentes`, `Grupcli`, `Almacen`, `Cta_rem` |
| `documentos`, `_lineas`, `_iva` de tipo `ALC` | `Albclit`, `Albclil`, `Albclib` |
| … de tipo `FAC` | `Facclit`, `Facclil`, `Facclib` |
| … de tipo `PEP` | `Pedprot`, `Pedprol` |
| … de tipo `ALP` | `Albprot`, `Albprol` |
| … de tipo `FAP` | `Facprot`, `Facprol`, `Facprob` |
| `recibos`, `recibos_pagos` | `Recibos` y `Pagdev` (ventas); `Recibosp` y `Pagdevp` (compras) |
| `subcuentas`, `cuentas` | `SubCta` |
| `asientos`, `partidas` | `Diario`, agrupado por `ASIEN`; conceptos largos en `DatAsi` |

Al extraer, los nombres de tablas y campos quedan en minúsculas (`facclit`, `nnumfac`).

### Reglas que hay que respetar

Ya las aplica el adaptador. La última columna dice en qué función de los scripts antiguos estaba cada una.

| Caso | Regla | En los scripts antiguos |
| --- | --- | --- |
| La serie `A` se repite todos los años | Serie con el año de la fecha: `A-1999`, `A-2000`… Con serie, número y año no hay facturas de cliente repetidas, ni siquiera entre carpetas | `codigo_factura` |
| El año sale de la fecha, no de la carpeta | `DBF01` tiene de 1999 a 2007, y algunas carpetas tienen facturas del año siguiente | `ejercicio_de_fecha` |
| 7 cabeceras de factura vacías en `DBF01` | Descartarlas con una incidencia | `filtro_factura_valida` |
| Maestros en 19 carpetas | Recorrerlas de la más reciente a la más antigua y quedarse con la primera ficha de cada código. Así no se pierden los clientes que ya no están en la última | – |
| 1.112 facturas en pesetas | `coddivisa` `PTS`, `tasaconv` 0,00601012 e importes en pesetas | `calc_tasaconv_documento` |
| Documentos exentos | Si el desglose va al 0 %, régimen según el país: Exento, U.E. o Exportaciones | `calc_regimeniva` |
| Países con códigos propios | Tabla `PAISES` | `codigo_pais` |
| IVA y recargo | Los de cada línea; en los exentos, 0 | `calc_iva_linea` |
| Factura del albarán | Las líneas de la factura dicen de qué albarán vienen; si no, el campo `cfactura` de `Albclit` | `calc_idfactura_albaran` |
| Albarán marcado como facturado (`lfacturado`) sin factura localizable | Se carga sin factura, pero **no** como pendiente, para que nadie lo vuelva a facturar. Queda en `incidencias` | – |
| Importes del diario | Las columnas en euros (`eurodebe`, `eurohaber`). Con ellas cuadran todos los asientos de los 27 años | `lee_diario` |
| Asiento de apertura | Se reconoce por el concepto | `marca_asientos_especiales` |
| Factura de cada asiento | Primero el campo `documento`; si no, `serie` y `factura` | `serie_numero` |
| Asiento de cada cobro | Por la factura que cita el concepto; si no, por cliente, importe y fecha | `facturas_del_concepto`, `enlaza_cobros` |

ContaPlus no tiene un libro de IVA aparte: la base, el tipo y la factura van en la propia línea del diario (`baseeuro`, `iva`, `factura`). Se ponen en los campos `libro`, `documento`, `base` e `iva` de `partidas`, y `registro_iva` puede quedar vacío.

### Para otro cliente con FacturaPlus

1. Cambia `copias`, `conta` y el número de carpetas en el script de configuración. Los nombres `fac_` y `con_` más número o año tienen que seguir igual: el orden de los nombres es el orden de las carpetas, de la más antigua a la más reciente.
2. Extrae, genera las equivalencias y repásalas.
3. Prueba primero con la última carpeta de FacturaPlus y su año de contabilidad: basta con quitar las demás de `origenes`. Después, todas.
4. Repasa las `incidencias` antes de cargar.

## 4. Lanzarla

```bash
createdb -T <bd_vacía_con_módulos> elyplast_pruebas
BD="dbname=elyplast_pruebas"
python3 migrar.py extraer  elyplast.json
python3 migrar.py adaptar  elyplast.json
python3 migrar.py cargar   elyplast.json --bd "$BD" --simular
python3 migrar.py cargar   elyplast.json --bd "$BD"
python3 migrar.py comparar elyplast.json --bd "$BD"
```

Antes de cargar hay que dar de alta la peseta, que el cargador no crea:

```sql
INSERT INTO divisas (coddivisa, descripcion, tasaconv, cifrasdec, codiso, simbolo)
VALUES ('PTS', 'PESETAS', 0.00601012, 0, '724', 'Pta');
```

Además de comparar contra el origen, se puede contrastar con la base real de Elyplast, solo leyendo: facturas y total por ejercicio, y debe y haber por ejercicio, deberían dar lo mismo en 1999–2025.

## 5. Ampliar el cargador

`migrate.py` cargaba datos que las tablas comunes todavía no tienen. Si hacen falta, se añaden a `esquema_comun.sql` y `cargar.py`, y quedan para todas las migraciones siguientes.

| Dato | Origen | Qué falta |
| --- | --- | --- |
| Existencias | `Stocks` | Solo la carga: la tabla común `stocks` ya existe |
| Precios especiales por cliente | `Atipicas` | Tabla común y carga (`articuloscli`) |
| Zonas y agencias de transporte | `Zonas`, `Transpor` | Tabla común y carga |
| Comentarios de artículo y de cliente | `Artcom`, `Clientec` | Campo común y carga |
| Recargo financiero | `Facclit` | Campo común; hoy se carga a 0 |
| Días de pago del cliente | `Clientes` | Campo común |

## 6. Ajustes finales

Son los de la [migración original](../migracion_elyplast/index.md#ajustes-finales), con estas diferencias:

- **Grupos de IVA (paso 3):** los `UPDATE` de `codgrupoivaneg` sobran. El cargador pone el grupo según el régimen que diga el adaptador, así que `gruposcontablesivaneg` tiene que estar rellena **antes** de cargar.
- **Régimen de los clientes (paso 3):** se decide en el adaptador, también Canarias como Exento.
- **`nogenerarasiento = false` (paso 2):** no lo lances sin pensarlo. Las facturas migradas ya llevan su asiento enlazado, y el campo a `true` evita que Eneboo genere otro.
- **Secuencias duplicadas (paso 7):** compruébalo igualmente.
