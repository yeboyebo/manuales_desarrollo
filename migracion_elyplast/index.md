# Migración Elyplast: FacturaPlus y ContaPlus

La migración pasa 27 años de histórico de Elyplast (1999–2025) a una base de datos PostgreSQL de Eneboo/Olula, en dos fases y siempre en este orden:

1. **FacturaPlus** con `migrate.py`: maestros (clientes, proveedores, artículos, formas de pago…), documentos de venta y compra, recibos y stock. Crea además los ejercicios que falten.
2. **ContaPlus** con `migrate_conta.py`: plan contable, subcuentas, asientos y partidas de cada ejercicio, y sus enlaces con las facturas y cobros que dejó la fase 1.

ContaPlus va después porque necesita los ejercicios, facturas y clientes que crea FacturaPlus. Dentro de cada fase, las carpetas se migran **de la más antigua a la más reciente**.

> Para migraciones nuevas, mira la [herramienta genérica](../migracion_generica/index.md) y [cómo se haría esta con ella](../migracion_generica/elyplast.md).

## Descargas

| Fichero | Para qué |
| --- | --- |
| [migrate.py](migrate.py) | Migra una carpeta `DBFnn` de FacturaPlus por ejecución |
| [migrate_conta.py](migrate_conta.py) | Migra una carpeta `EMPnn`/`Empnn` de ContaPlus por ejecución |
| [guion_migracion_elyplast.txt](guion_migracion_elyplast.txt) | Guion original de la migración, del que sale este manual |

Las copias de FacturaPlus y ContaPlus no están en el repositorio (contienen datos del cliente). En el equipo donde se hizo la migración están en `/home/pozuelo/clientes/elyplast/facturaplus/Copias`:

| Copia | Ruta dentro de `Copias` | Contenido |
| --- | --- | --- |
| FacturaPlus | `copiaFactu/GES2012_/DBF01` … `DBF19` | FacturaPlus Élite 2012, copia del 27-11-2025 |
| ContaPlus | `copiaConta/CON2012/EMP01` … `Emp32`, `EMP98`, `EMP99` | ContaPlus Élite 2012, copia del 27-11-2025 |

En este manual, los comandos se lanzan desde la carpeta que contiene los dos scripts y la carpeta `Copias`.

## Requisitos previos

Antes de lanzar ningún script, la base de datos destino tiene que estar creada y con los módulos cargados.

1. **Crear la base de datos** (por ejemplo `elyplast`) y cargar en ella todos los módulos de Eneboo.
2. **Entrar en todos los módulos** una vez desde la aplicación, para que se creen sus tablas y datos iniciales.
3. **Comprobar que existe al menos un ejercicio** y la empresa. `migrate.py` crea cada ejercicio nuevo copiando la configuración contable del más antiguo que exista, y toma la divisa e id de la primera empresa.
4. **Comprobar el ejercicio 2026 y su plan contable.** `migrate_conta.py` copia por defecto el plan contable (grupos, epígrafes y cuentas) del ejercicio 2026 (`--plan-desde`).
5. **Python 3 con `dbf` y `psycopg2`.** Para comprobarlo: `python3 -c "import dbf, psycopg2"`.
6. **Hacer una copia de la base de datos** antes de empezar (`pg_dump`). Los scripts borran y recargan tablas.

Los dos scripts reciben la conexión como un solo argumento separado por comas: `usuario,contraseña,bbdd[,host,puerto]`. Host y puerto son opcionales (por defecto `localhost` y `5432`). En este manual se usa la variable `CONN` para no repetirla:

```bash
cd /home/pozuelo/clientes/elyplast/facturaplus
CONN="<usuario>,<contraseña>,elyplast"
```

## Fase 1: migración de FacturaPlus

Se lanza `migrate.py` una vez por carpeta, de `DBF01` a `DBF19`, en orden. Cada carpeta es un ejercicio de FacturaPlus:

| Carpeta | Ejercicios que contiene |
| --- | --- |
| `DBF01` | 1999 a 2007 (la empresa original, ELYPLAST S.A.) |
| `DBF02` … `DBF19` | Un año cada una: `DBF02` = 2008 … `DBF19` = 2025 |

**Uso:** `python3 migrate.py <carpeta> <conexión> [--borrar-documentos] [--verbose]`

- `--borrar-documentos` (`-b`): vacía también las tablas de documentos antes de cargar. **Solo en la primera carpeta (`DBF01`)**: en las siguientes los documentos se acumulan.
- `--verbose` (`-v`): imprime cada sentencia SQL. Mucho más lento; solo para depurar.

### Paso 1: la primera carpeta, vaciando documentos

```bash
python3 migrate.py Copias/copiaFactu/GES2012_/DBF01 "$CONN" --borrar-documentos 2>&1 | tee migra_DBF01.log
```

### Paso 2: el resto de carpetas, de la más antigua a la más reciente

```bash
for n in $(seq -w 2 19); do
  python3 migrate.py Copias/copiaFactu/GES2012_/DBF$n "$CONN" 2>&1 | tee migra_DBF$n.log
  [ "${PIPESTATUS[0]}" -eq 0 ] || { echo "Error en DBF$n"; break; }
done
```

El bucle se para en la primera carpeta que falle. Corrige el problema y relanza desde esa carpeta: los documentos que ya estén migrados se rehacen, no se duplican.

### Qué hace cada ejecución

- **Maestros** (zonas, familias, artículos, formas de pago, agentes, clientes, proveedores, direcciones, cuentas bancarias, tarifas…) y **stock**: se borran y se vuelven a cargar en cada carpeta. Por eso el orden importa: el estado final es el del último ejercicio.
- **Documentos** (albaranes, facturas y recibos de cliente; pedidos, albaranes, facturas y recibos de proveedor): se acumulan. Si un documento ya existe, se borra con sus líneas y se vuelve a cargar.
- **Ejercicios:** si una fecha no cae en ningún ejercicio, lo crea (`EJERCICIO AAAA`, abierto) copiando la configuración del más antiguo.
- **Pesetas:** los ejercicios anteriores a 2002 vienen en pesetas y se convierten a euros (166,386 PTA/€).
- Al final imprime un **RESUMEN** con las filas cargadas, rehechas y descartadas por entidad, y la línea `MIGRACION FINALIZADA`.

## Comprobaciones tras FacturaPlus

Antes de pasar a ContaPlus, confirma que las 19 carpetas han terminado y que están todos los ejercicios.

- [ ] Cada log termina en `MIGRACION FINALIZADA`: `grep -L "MIGRACION FINALIZADA" migra_DBF*.log` no debe listar ningún fichero.
- [ ] Revisa en el RESUMEN de cada log las filas "descartadas del fichero" y "ya estaban y se han rehecho".
- [ ] Existen los ejercicios de 1999 a 2025 (los crea la migración), además de 2026.
- [ ] Hay facturas de cliente en todos los años.

Consultas de comprobación:

```sql
-- Ejercicios: deben salir 1999 a 2026
SELECT codejercicio, estado, plancontable FROM ejercicios ORDER BY codejercicio;

-- Facturas de cliente y proveedor por ejercicio
SELECT codejercicio, count(*) FROM facturascli GROUP BY 1 ORDER BY 1;
SELECT codejercicio, count(*) FROM facturasprov GROUP BY 1 ORDER BY 1;
```

Como referencia, la copia tiene 4.212 facturas de cliente en `DBF01` (1999–2007), 453 en `DBF02` (2008) y 603 en `DBF19` (2025).

## Fase 2: migración de ContaPlus

Se lanza `migrate_conta.py` una vez por carpeta de Elyplast, de 1999 a 2025, en orden. Son **27 carpetas**: la copia tiene 34, pero 7 son de otras empresas y no se migran.

| Carpetas | Ejercicio | Se migra |
| --- | --- | --- |
| `EMP02` | 1999 | Sí |
| `EMP04`, `EMP05`, `EMP06` | 2000, 2001, 2002 | Sí |
| `EMP08`, `EMP10`, `EMP12` | 2003, 2004, 2005 | Sí |
| `EMP13` … `EMP19` | 2006 … 2012 | Sí |
| `Emp20` … `Emp32` | 2013 … 2025 | Sí |
| `EMP01` | Empresa de pruebas | No |
| `EMP03`, `EMP07`, `EMP09`, `EMP11` | Datacom Multimedia, S.L. | No |
| `EMP98`, `EMP99` | Gestora Bar Indiana | No |

Hasta la 19 las carpetas van en mayúsculas (`EMP19`) y desde la 20 en capitalizado (`Emp20`). El script comprueba que cada carpeta es de Elyplast y que sus apuntes son del año esperado; si no, se para.

**Uso:** `python3 migrate_conta.py <carpeta> <conexión> [opciones]`

### Paso 1: probar una carpeta sin dejar rastro (recomendado)

```bash
python3 migrate_conta.py Copias/copiaConta/CON2012/EMP02 "$CONN" --dry-run
```

`--dry-run` hace todo y deshace al final. Sirve para ver avisos y recuentos antes de cargar.

### Paso 2: las 27 carpetas, de la más antigua a la más reciente

```bash
CARPETAS="EMP02 EMP04 EMP05 EMP06 EMP08 EMP10 EMP12 EMP13 EMP14 EMP15 EMP16 EMP17 EMP18 EMP19
Emp20 Emp21 Emp22 Emp23 Emp24 Emp25 Emp26 Emp27 Emp28 Emp29 Emp30 Emp31 Emp32"
for c in $CARPETAS; do
  python3 migrate_conta.py Copias/copiaConta/CON2012/$c "$CONN" 2>&1 | tee migra_conta_$c.log
  [ "${PIPESTATUS[0]}" -eq 0 ] || { echo "Error en $c"; break; }
done
```

### Qué hace cada ejecución

- **Rehace por completo su ejercicio:** borra y vuelve a cargar el plan contable, las subcuentas, los asientos y las partidas de ese año. No toca los demás ejercicios, así que relanzar una carpeta no duplica nada.
- **Plan contable:** lo copia del ejercicio 2026 (`--plan-desde`). Por eso 2026 no se puede migrar.
- **Asientos:** ContaPlus no tiene cabeceras; se forman agrupando el diario por número de asiento. Los importes son los de las columnas en euros; los de pesetas quedan como importe en divisa `PTS`.
- **Enlaces:** relaciona asientos con las facturas de venta, los cobros (`pagosdevolcli`) y las subcuentas de clientes y proveedores migrados en la fase 1.

### Opciones

| Opción | Para qué |
| --- | --- |
| `--dry-run`, `-n` | Ejecuta todo y deshace al final |
| `--ejercicio AAAA`, `-e` | Fuerza el ejercicio destino |
| `--plan-desde AAAA` | Ejercicio del que se copia el plan contable (por defecto 2026) |
| `--sin-enlaces` | Solo carga la contabilidad; no toca facturas, cobros ni clientes/proveedores |
| `--solo-enlaces` | No recarga la contabilidad; solo rehace los enlaces de un ejercicio ya migrado |
| `--no-rehacer` | Se para si el ejercicio ya tiene asientos, en vez de rehacerlo |
| `--sin-enlace-cliente` | No enlaza por cliente + importe + fecha los cobros sin número de factura |
| `--verbose`, `-v` | Imprime cada sentencia SQL (lento) |

## Comprobaciones y ajustes finales

Cuando terminen las dos fases, comprueba la contabilidad y haz los ajustes del guion de migración, en este orden.

### Comprobar la contabilidad

- [ ] Ningún log de ContaPlus termina en error: revisa el resumen y los avisos de cada `migra_conta_*.log`.
- [ ] Cada ejercicio de 1999 a 2025 tiene asientos y cuadra (debe = haber).

```sql
SELECT a.codejercicio, count(DISTINCT a.idasiento) AS asientos,
       sum(p.debe) AS debe, sum(p.haber) AS haber
FROM co_asientos a JOIN co_partidas p ON p.idasiento = a.idasiento
GROUP BY 1 ORDER BY 1;
```

### Ajustes finales

1. **Datos de empresa y Verifactu.** Completa los datos de la empresa y activa Verifactu.
2. **Generar asientos en las facturas de cliente:**

    ```sql
    UPDATE facturascli SET nogenerarasiento = false;
    ```

3. **Régimen y grupo de IVA de clientes y documentos** (configuración de Verifactu). Borra los grupos de IVA de negocio, asigna el régimen a los clientes según sus documentos y su provincia, y pasa ese régimen a grupo de IVA en clientes, presupuestos, pedidos, albaranes y facturas:

    ```sql
    DELETE FROM gruposcontablesivaneg;

    UPDATE clientes SET regimeniva = 'U.E.', tipoidfiscal = 'NIF/IVA' WHERE codcliente IN (SELECT codcliente FROM albaranescli WHERE regimeniva = 'U.E.');
    UPDATE clientes SET regimeniva = 'U.E.', tipoidfiscal = 'NIF/IVA' WHERE codcliente IN (SELECT codcliente FROM facturascli WHERE regimeniva = 'U.E.');
    UPDATE clientes SET regimeniva = 'Exportaciones', tipoidfiscal = 'Otro' WHERE codcliente IN (SELECT codcliente FROM albaranescli WHERE regimeniva = 'Exportaciones');
    UPDATE clientes SET regimeniva = 'Exportaciones', tipoidfiscal = 'Otro' WHERE codcliente IN (SELECT codcliente FROM facturascli WHERE regimeniva = 'Exportaciones');
    UPDATE clientes SET regimeniva = 'Exento' WHERE codcliente IN (SELECT codcliente FROM dirclientes WHERE provincia = 'LAS PALMAS');
    UPDATE clientes SET regimeniva = 'Exento' WHERE codcliente IN (SELECT codcliente FROM dirclientes WHERE provincia = 'SANTA CRUZ DE TENERIFE');

    UPDATE clientes        SET codgrupoivaneg = 'NACIONAL' WHERE regimeniva = 'General';
    UPDATE presupuestoscli SET codgrupoivaneg = 'NACIONAL' WHERE regimeniva = 'General';
    UPDATE pedidoscli      SET codgrupoivaneg = 'NACIONAL' WHERE regimeniva = 'General';
    UPDATE albaranescli    SET codgrupoivaneg = 'NACIONAL' WHERE regimeniva = 'General';
    UPDATE facturascli     SET codgrupoivaneg = 'NACIONAL' WHERE regimeniva = 'General';

    UPDATE clientes        SET codgrupoivaneg = 'EXPORT' WHERE regimeniva = 'Exportaciones';
    UPDATE presupuestoscli SET codgrupoivaneg = 'EXPORT' WHERE regimeniva = 'Exportaciones';
    UPDATE pedidoscli      SET codgrupoivaneg = 'EXPORT' WHERE regimeniva = 'Exportaciones';
    UPDATE albaranescli    SET codgrupoivaneg = 'EXPORT' WHERE regimeniva = 'Exportaciones';
    UPDATE facturascli     SET codgrupoivaneg = 'EXPORT' WHERE regimeniva = 'Exportaciones';

    UPDATE clientes        SET codgrupoivaneg = 'EXENTO' WHERE regimeniva = 'Exento';
    UPDATE presupuestoscli SET codgrupoivaneg = 'EXENTO' WHERE regimeniva = 'Exento';
    UPDATE pedidoscli      SET codgrupoivaneg = 'EXENTO' WHERE regimeniva = 'Exento';
    UPDATE albaranescli    SET codgrupoivaneg = 'EXENTO' WHERE regimeniva = 'Exento';
    UPDATE facturascli     SET codgrupoivaneg = 'EXENTO' WHERE regimeniva = 'Exento';

    UPDATE clientes        SET codgrupoivaneg = 'U.E.' WHERE regimeniva = 'U.E.';
    UPDATE presupuestoscli SET codgrupoivaneg = 'U.E.' WHERE regimeniva = 'U.E.';
    UPDATE pedidoscli      SET codgrupoivaneg = 'U.E.' WHERE regimeniva = 'U.E.';
    UPDATE albaranescli    SET codgrupoivaneg = 'U.E.' WHERE regimeniva = 'U.E.';
    UPDATE facturascli     SET codgrupoivaneg = 'U.E.' WHERE regimeniva = 'U.E.';
    ```

4. **Revisar el ejercicio 2026.** Si hay que rehacerlo, borra solo su ejercicio fiscal (los `DELETE`) y crea su plan contable copiándolo de 2024.
5. **Crear los usuarios** en `flusers`, `flgroups` y `usuarios`, con su token.
6. **Dar permisos al grupo admin:**

    ```sql
    INSERT INTO flpermissions (value, idrule, idgroup) VALUES (true, 'general', 'admin');
    ```

7. **Comprobar que ninguna serie tiene dos secuencias en 2026:**

    ```sql
    SELECT codserie, count(*) FROM secuenciasejercicios
    WHERE codejercicio = '2026' GROUP BY codserie HAVING count(*) > 1;
    ```

## Problemas frecuentes

| Mensaje o síntoma | Causa | Qué hacer |
| --- | --- | --- |
| `El ejercicio AAAA no existe en eneboo` (ContaPlus) | La fase 1 no creó ese año | Comprueba que `DBF01` (1999–2007) y el resto de carpetas de FacturaPlus terminaron bien |
| `La carpeta X no es de ELYPLAST` | Es de otra empresa (pruebas, Datacom, Bar Indiana) | No la migres; si de verdad hace falta, `--ejercicio AAAA` |
| `La carpeta X debería ser del ejercicio A pero sus apuntes son de B` | Carpeta equivocada | Revisa que la carpeta corresponde al año de la tabla de la fase 2 |
| `El ejercicio 2026 es el que se usa como plan contable de referencia` | Se intentó migrar el ejercicio que sirve de plan | Usa otro `--plan-desde` o no migres ese año |
| `N apuntes con fecha fuera del ejercicio` | Asientos con fechas de otro año | Corrige las fechas en origen o fuerza el ejercicio con `--ejercicio` |
| `El ejercicio AAAA ya tiene N asientos migrados` | Se usó `--no-rehacer` | Quítalo para recargarlo, o usa `--solo-enlaces` |
| `Subcuenta de mas de N digitos` (FacturaPlus) | Una subcuenta no cabe en la longitud del ejercicio | Revisa la longitud de subcuenta del ejercicio que se copia |
| Maestros con datos antiguos | Se migró una carpeta antigua después de una reciente | Vuelve a lanzar la carpeta más reciente (`DBF19`) |

### Diferencias del guion con las copias

- **`DBF20` no existe.** El guion indica migrar FacturaPlus hasta `DBF20`, pero la copia solo tiene `DBF01` a `DBF19` (2025 es `DBF19`). Este manual migra hasta `DBF19`.
- **Falta `EMP13` en el guion.** El guion salta de `EMP12` a `EMP14`, pero `EMP13` es Elyplast 2006 y el script la reconoce como de Elyplast. Este manual la incluye; sin ella, 2006 se quedaría sin contabilidad.
