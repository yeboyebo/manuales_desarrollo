# Instalación en el grupo Mayton paso a paso

Este manual explica cómo instalar una versión nueva de Eneboo en **todas las bases de datos del grupo
Mayton**. Está escrito a partir de la instalación del 07-12-2026 (instalación 399), en la que se instaló en
las 15 bases de datos sin perder ni un registro.

Sigue los pasos **en orden y base de datos por base de datos**. No empieces la siguiente hasta terminar la
anterior. Si algo no sale como dice el manual, **para** y mira [Si algo sale mal](#si-algo-sale-mal).

> **Las dos reglas de oro**
> 1. **Cada base de datos lleva su paquete.** Si cargas el paquete equivocado, Eneboo no avisa: le cambia la
>    funcionalidad a esa base de datos. Mira la tabla [Qué paquete lleva cada base de datos](#qué-paquete-lleva-cada-base-de-datos)
>    antes de cada carga.
> 2. **Nunca regeneres sin copia de seguridad y sin recuento de registros.** Hace un par de años, al
>    regenerar `mayton`, se borraron todos los recibos de clientes (`reciboscli`). El recuento antes/después
>    sirve para detectarlo en el momento.

---

## Resumen: qué vas a hacer en cada base de datos

| Paso | Qué haces | Dónde |
|---|---|---|
| 0 | Preparar los paquetes y el equipo (una vez por instalación) | Tu equipo y el equipo Linux de Mayton |
| 1 | Comprobar que no hay nadie trabajando | Terminal |
| 2 | Copia de seguridad | Terminal |
| 3 | Contar los registros **antes** | Terminal |
| 4 | Revisar tablas que no son InnoDB (y borrar la vista `v_accesomodulos` si existe) | Terminal |
| 5 | Cargar **el paquete que toca** y regenerar | Eneboo |
| 6 | Contar los registros **después** y comparar | Terminal |
| 7 | Arreglar las collations con `yb_post_instalacion` | Terminal |
| 8 | Crear las vistas (`creaVistas`) y comprobar | Eneboo y terminal |

Al acabar todas: [Después de instalar](#después-de-instalar).

---

## Palabras que vas a ver

| Palabra | Qué es |
|---|---|
| **fun_prifer** | Funcionalidad de casi todas las empresas del grupo. Lleva `fun_mayton` dentro. |
| **fun_mayton** | Funcionalidad de la base de datos `mayton`. |
| **fun_wiipii**, **fun_gesbrand** | Funcionalidades propias de `wiipii` y `gesbrand`. También llevan `fun_mayton` dentro. |
| **MariaDB / MySQL** | Los programas que guardan las bases de datos. Mayton usa MariaDB en dos servidores y MySQL 8 en Conpro. Se manejan con los mismos comandos (`mysql`, `mysqldump`). |
| **Regenerar** | Opción de Eneboo (Mr. Proper) que adapta las tablas a la versión nueva. Es el paso delicado. |
| **Collation** | Regla para comparar textos. Si en una misma base de datos hay tablas `utf8_unicode_ci` y `utf8_general_ci`, MySQL da *Illegal mix of collations*. |
| **`yb_post_instalacion`** | Procedimiento nuestro que iguala las collations y prepara `v_accesomodulos`. Ver [`post_instalacion_collations.sql`](./post_instalacion_collations.sql). |
| **`v_accesomodulos`** | Vista del módulo de mantenimiento. La regeneración la estropea; se rehace con el proceso `creaVistas`. |
| **InnoDB / MyISAM** | Tipos de tabla. Eneboo necesita InnoDB (con transacciones). Si hay tablas MyISAM, Mr. Proper pregunta y, si contestas *No*, se para. |

---

## Servidores y bases de datos

| Servidor | Dirección | Programa | Usuario | Bases de datos nuestras |
|---|---|---|---|---|
| **Principal** | `192.168.0.217:3306` | MariaDB 10.11 | `infosialadmin` | mayton, prifer, inmoprinver, prinver, boxplace, mirissa, oalma, sampiro, faromed, inver_plataformas, speed |
| **Segundo** (`urano`) | `192.168.0.93:3306` | MariaDB 10.11 (Debian) | `infosial` | tecurso, wiipii, gesbrand |
| **Tercero** (Conpro, `ARION2`) | `192.168.100.135:3306` | MySQL 8.0.18 | `infosial` | conpro |

Las contraseñas están en Bitwarden.

- Al **Principal** y al **Segundo** se llega desde el equipo Linux **`pc-maria`** de Mayton (por AnyDesk).
- A **Conpro** solo se llega desde el equipo Linux **`pc-tienda2`** de Conpro (por AnyDesk). Detalles
  propios de Conpro en [Instalación en Conpro](./instalacion_conpro.md).

**Bases de datos que NO son nuestras y no se tocan nunca:** `mayton_doc`, `mayton_mail`, `mayton_web`,
`catalogo_workteam`, `workteam_web_articulos`, `histomayton`, `los3silvares` (Principal) y `wiipii_pruebas`
(Segundo).

### Qué paquete lleva cada base de datos

| Base de datos | Servidor | Funcionalidad | Paquete (`~/paquetes_clientes/...`) |
|---|---|---|---|
| prifer (empresa "Prifer 4") | Principal | fun_prifer | `prifer/prifer_AAAAMMDDTHHMM.eneboopkg` |
| inmoprinver | Principal | fun_prifer | `prifer/...` |
| prinver | Principal | fun_prifer | `prifer/...` |
| boxplace | Principal | fun_prifer | `prifer/...` |
| mirissa | Principal | fun_prifer | `prifer/...` |
| oalma | Principal | fun_prifer | `prifer/...` |
| sampiro | Principal | fun_prifer | `prifer/...` |
| faromed | Principal | fun_prifer | `prifer/...` |
| inver_plataformas | Principal | fun_prifer | `prifer/...` |
| speed | Principal | fun_prifer | `prifer/...` |
| **mayton** | Principal | **fun_mayton** | **`mayton/mayton_...eneboopkg`** |
| tecurso | Segundo | fun_prifer | `prifer/...` |
| **wiipii** | Segundo | **fun_wiipii** | **`wiipii/wiipii_...eneboopkg`** |
| **gesbrand** | Segundo | **fun_gesbrand** | **`gesbrand/gesbrand_...eneboopkg`** |
| conpro | Tercero | fun_prifer | `prifer/...` |

Si alguna vez dudas de qué funcionalidad lleva una base de datos, mira los últimos paquetes cargados en ella:
```sh
mysql $H <bd> -e "SELECT id, actual, fecha, hora, nombre FROM flupdates ORDER BY id DESC LIMIT 3"
```
El nombre del paquete (`prifer_...`, `mayton_...`, `wiipii_...`) dice cuál es.

---

## Paso 0. Preparar (una vez por instalación)

### 0.1. Los paquetes

En tu equipo, con `main` actualizado (ver [Eneboo tools / Crear paquetes](../eneboo-tools/paquetes.md)):
```sh
paquete fun_prifer
paquete fun_mayton
paquete fun_wiipii       # solo si hay que instalar en wiipii
paquete fun_gesbrand     # solo si hay que instalar en gesbrand
```
Cada uno se guarda en `~/paquetes_clientes/<nombre>/` con la fecha y la hora en el nombre. Cópialos a
`pc-maria` y, si se instala Conpro, a `pc-tienda2`.

**No hagas dos builds a la vez** (por ejemplo, tú y un compañero): se pisan y el paquete sale roto.

### 0.2. Avisar

- Avisa a Mayton de que vas a instalar. La regeneración de `mayton` tarda bastante y no debe haber nadie
  trabajando en ella.
- `wiipii` está conectada con la tienda WooCommerce: avisa de que, mientras dure, la sincronización no
  funcionará.

### 0.3. Los scripts en el equipo Linux

En `pc-maria` (y en `pc-tienda2` si se instala Conpro) tienen que estar en la carpeta personal:

| Fichero | Para qué |
|---|---|
| [`conteo_registros.sh`](./conteo_registros.sh) | Cuenta los registros de todas las tablas y compara antes/después. Solo lee. |
| [`post_instalacion_collations.sql`](./post_instalacion_collations.sql) | Crea el procedimiento `yb_post_instalacion` |
| [`diagnostico_collations.sql`](./diagnostico_collations.sql) | Opcional: resumen de collations de todas las bases de datos de un servidor |

Compruébalo:
```sh
cd ~; ls -l conteo_registros.sh post_instalacion_collations.sql
```
Si falta `conteo_registros.sh`, cópialo de este repositorio y dale permisos con `chmod +x conteo_registros.sh`.

> **Cuidado:** no escribas nunca `>./conteo_registros.sh` (con `>` delante): vacía el script y a partir de
> ahí no hace nada sin dar error. Si te pasa, vuelve a copiarlo.

### 0.4. Las variables de conexión

Todos los comandos del manual usan dos variables. **Cámbialas cada vez que cambies de servidor** y
comprueba siempre con `@@hostname` dónde estás.

Principal:
```sh
H="-h 192.168.0.217 -P 3306 -u infosialadmin -p"
export MYH="-h 192.168.0.217 -P 3306 -u infosialadmin"
mysql $H -N -e "SELECT @@hostname"
```

Segundo:
```sh
H="-h 192.168.0.93 -P 3306 -u infosial -p"
export MYH="-h 192.168.0.93 -P 3306 -u infosial"
mysql $H -N -e "SELECT @@hostname"        # tiene que salir urano
```

Conpro (desde `pc-tienda2`):
```sh
H="-h 192.168.100.135 -P 3306 -u infosial -p"
export MYH="-h 192.168.100.135 -P 3306 -u infosial"
mysql $H -N -e "SELECT @@hostname"        # tiene que salir ARION2
```

`H` lo usan `mysql` y `mysqldump`; `MYH` lo usa `conteo_registros.sh`. Si olvidas el `export MYH`, el
recuento se hace **en el servidor Principal** aunque estés instalando en otro.

---

## Pasos 1 a 8, para cada base de datos

Empieza cada base de datos poniendo su nombre:
```sh
BD=prifer
```
Todos los comandos siguientes usan `$BD`.

### Paso 1. Comprobar que no hay nadie trabajando

```sh
mysql $H -e "SELECT user, SUBSTRING_INDEX(host,':',1) equipo, COUNT(*) FROM information_schema.PROCESSLIST WHERE db='$BD' GROUP BY user, equipo"
```
- Si no sale nada, o solo sales tú, sigue.
- Si sale alguien, espera o avisa.
- En el **Segundo** y en **Conpro**, el usuario `infosial` solo ve sus propias conexiones: esta consulta no
  sirve. Confirma con Mayton que nadie trabaja en esa base de datos.

### Paso 2. Copia de seguridad

No bloquea la base de datos: los usuarios pueden seguir trabajando mientras se hace.
```sh
F=${BD}_$(date +%Y%m%dT%H%M).sql.gz
mysqldump $H --single-transaction --quick --routines --triggers --events --no-tablespaces $BD | gzip > "$F"
ls -lh "$F"; zcat "$F" | tail -1
```
- La última línea tiene que ser `-- Dump completed on ...`. Si no sale, la copia se ha cortado: **no sigas**
  y repítela.
- **En Conpro** quita `--routines` y `--events`: `infosial` no puede leer el código del procedimiento y la
  copia se corta (*insufficient privileges to SHOW CREATE PROCEDURE*). No pasa nada: el procedimiento está en
  este repositorio.
- Si te quedas sin espacio, mira cuánto queda con `df -h ~`.

### Paso 3. Contar los registros antes

```sh
cd ~; ./conteo_registros.sh $BD antes
```
Pide la contraseña una vez y guarda el resultado en `conteo_<bd>_antes.tsv`. Sale algo así:
```
Tablas contadas: 594  -> conteo_mayton_antes.tsv
Registros totales: 60692498
```
En `mayton` tarda unos minutos (son más de 60 millones de registros). En `mayton` apunta también las tablas
importantes:
```sh
grep -E "^(reciboscli|recibosprov|facturascli|facturasprov|co_asientos|co_partidas)\b" conteo_mayton_antes.tsv
```

### Paso 4. Revisar las tablas que no son InnoDB

```sh
mysql $H $BD -e "SELECT table_name, table_type, engine FROM information_schema.tables WHERE table_schema=DATABASE() AND (engine IS NULL OR engine<>'InnoDB')"
```

| Qué sale | Qué hacer |
|---|---|
| Nada | Sigue al paso 5. |
| `v_accesomodulos \| VIEW \| NULL` | Bórrala: `mysql $H $BD -e "DROP VIEW v_accesomodulos"`. Si no, Mr. Proper pregunta *"Existen tablas que no son del tipo INNODB…"* y, si contestas *No*, **no regenera**. Se vuelve a crear en el paso 8. |
| Tablas `MyISAM` | Pásalas a InnoDB antes de regenerar (ver abajo). |

Para pasar a InnoDB las tablas MyISAM, primero genera los comandos y revísalos (esto no cambia nada):
```sh
mysql $H $BD -N -e "SELECT CONCAT('ALTER TABLE \`', table_name, '\` ENGINE=InnoDB;') FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE' AND engine<>'InnoDB'" > ${BD}_a_innodb.sql
wc -l ${BD}_a_innodb.sql; cat ${BD}_a_innodb.sql
```
Después, con Eneboo cerrado y nadie conectado, ejecútalos y comprueba:
```sh
mysql $H $BD < ${BD}_a_innodb.sql
mysql $H $BD -e "SELECT engine, COUNT(*) FROM information_schema.tables WHERE table_schema=DATABASE() AND table_type='BASE TABLE' GROUP BY engine"
```
Solo debe salir `InnoDB`. Si alguna tabla MyISAM es muy grande (cientos de miles de filas o más), consúltalo
antes: la conversión puede tardar.

### Paso 5. Cargar el paquete y regenerar

1. Abre Eneboo y entra en la base de datos. **Comprueba en la barra de título que es la que toca.**
2. Comprueba en la tabla [Qué paquete lleva cada base de datos](#qué-paquete-lleva-cada-base-de-datos) qué
   paquete le corresponde.
3. **Sistema → Cargar Paquete de Módulos** y elige ese paquete.
4. Regenera la base de datos (Mr. Proper). **No lo interrumpas**: en `mayton` tarda bastante.
5. Cierra Eneboo.

Si Mr. Proper pregunta *"Existen tablas que no son del tipo INNODB…"*, te has saltado el paso 4. Contesta
*No*, cierra Eneboo, haz el paso 4 y vuelve a regenerar.

### Paso 6. Contar los registros después y comparar

```sh
./conteo_registros.sh $BD despues
```
El script compara con el recuento de antes y saca dos listas:

```
=== Tablas con MENOS registros que antes (revisar) ===
flmetadata                               antes=614 despues=606

=== Tablas con mas registros que antes (normal si alguien trabaja o tablas nuevas) ===
accesomodulos                            antes=47500 despues=47504
flupdates                                antes=291 despues=292
```

| Qué ves | ¿Es normal? |
|---|---|
| `(ninguna)` en la lista de MENOS | Sí, lo mejor. |
| Solo `flmetadata` o `flvar` en la lista de MENOS | Sí: son cachés internas de Eneboo. |
| **Cualquier otra tabla** en la lista de MENOS | **No. PARA.** No sigas, no avises a los usuarios y consúltalo. Tienes la copia del paso 2. |
| `flfiles`, `flupdates`, `accesomodulos`, `flserial`, `flmetadata` en la de MÁS | Sí: las cambia el propio paquete. |
| Alguna tabla de datos (por ejemplo, `presupuestoscli`) en la de MÁS | Sí: alguien ha trabajado mientras tanto. |
| Hay más tablas que antes | Sí: son tablas nuevas del paquete (vacías). |

### Paso 7. Arreglar las collations

Con Eneboo cerrado. Primero carga el procedimiento (no cambia ninguna tabla; si ya existía lo sustituye):
```sh
mysql $H $BD < post_instalacion_collations.sql
```
Después, **la prueba**, que no cambia nada:
```sh
mysql $H $BD -e "CALL yb_post_instalacion(0)"
```
Sale una tabla con lo que haría y otra con cuántas tablas hay de cada collation. Por ejemplo, en `mayton`:
```
| 1 | CONVERT | costesindirectos | SIMULADO | ALTER TABLE `costesindirectos` CONVERT TO ... utf8_unicode_ci |
...
|23 | DROP    | v_accesomodulos  | SIMULADO | Es tabla vacía: se borraría |
```

| Qué propone | Qué hacer |
|---|---|
| Solo `DROP v_accesomodulos` (tabla vacía) | Normal. Lanza el `CALL(1)`. |
| `CONVERT` de varias tablas | Normal en `prifer`, `mayton` y `conpro` (ver tabla de abajo). Mira antes cuántas filas tienen (en `conteo_<bd>_despues.tsv`); si alguna pasa de cientos de miles, consúltalo. |
| `CONVERT` en una base de datos que tenía todas las tablas en `utf8_bin` | **No es lo esperado.** Consúltalo antes del `CALL(1)`. |
| `NADA - Ya es vista` | Ya está bien; no hace falta el `CALL(1)`. |
| `NADA - No existe: lanzar creaVistas` | Ve directamente al paso 8. |

Después, **de verdad**:
```sh
mysql $H $BD -e "CALL yb_post_instalacion(1)"
```
Todas las líneas deben poner `OK`, y en la segunda tabla **no debe quedar ninguna `utf8_general_ci`**.

Qué collations deben quedar (a 07-12-2026):

| Base de datos | Collations al terminar |
|---|---|
| mayton | ~591 `utf8mb3_unicode_ci` + 2 `latin1_swedish_ci` |
| prifer | `utf8mb3_unicode_ci` (ninguna `general_ci`) |
| conpro | ~515 `utf8_unicode_ci` + 22 `utf8_bin` + 1 `latin1_swedish_ci` |
| Todas las demás | todas `utf8mb3_bin` (sin mezcla: no hay nada que convertir) |

`latin1` y `utf8_bin` no causan el error de *Illegal mix*: el procedimiento no las toca a propósito.

### Paso 8. Crear las vistas y comprobar

1. Abre Eneboo en esa base de datos.
2. **Mantenimiento → Procesos**, busca `creaVistas` (*Crear vistas*) y ejecútalo. No debe salir ningún error.
3. Comprueba:
   ```sh
   mysql $H $BD -e "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='v_accesomodulos'"
   ```
   Tiene que salir **`VIEW`**.

`gesbrand` no tiene el módulo de mantenimiento: ni tiene `v_accesomodulos` ni se puede lanzar `creaVistas`.
Es normal; en `gesbrand` el paso 8 no se hace.

Base de datos terminada. Pasa a la siguiente (vuelve al [paso 1](#paso-1-comprobar-que-no-hay-nadie-trabajando)
con el nuevo `BD=...`).

---

## Orden recomendado

1. **Principal, empresas pequeñas de fun_prifer**: prifer, inmoprinver, prinver, boxplace, mirissa, oalma,
   sampiro, faromed, inver_plataformas, speed. Tardan pocos minutos cada una.
2. **mayton** (paquete **fun_mayton**), cuando no haya nadie trabajando: es la grande.
3. **Segundo**: cambia `H` y `MYH`. tecurso (fun_prifer), wiipii (fun_wiipii), gesbrand (fun_gesbrand).
4. **Conpro** desde `pc-tienda2`: cambia `H` y `MYH`. Ver también [Instalación en Conpro](./instalacion_conpro.md).

Lleva una lista y ve tachando. Ejemplo de la instalación del 07-12-2026:

| BD | Copia | Antes | No InnoDB | Paquete | Después | Collations | Vista |
|---|---|---|---|---|---|---|---|
| prifer | ✔ | — | — | prifer | — | 47 convertidas | VIEW |
| prinver | ✔ | ✔ | VIEW → DROP | prifer | ✔ | bin | VIEW |
| speed | ✔ | ✔ | 25 MyISAM → InnoDB | prifer | ✔ | bin | VIEW |
| mayton | ✔ | ✔ | flserial MyISAM → InnoDB | **mayton** | ✔ | 22 convertidas | VIEW |
| wiipii | ✔ | ✔ | VIEW → DROP | **wiipii** | ✔ | bin | VIEW |
| gesbrand | ✔ | ✔ | — | **gesbrand** | ✔ | bin | (no tiene) |
| conpro | ✔ (sin routines) | ✔ | VIEW → DROP | prifer | ✔ | 7 convertidas | VIEW |

---

## Después de instalar

- Avisa a Mayton de que ya pueden trabajar, y a quien lleve la tienda de `wiipii` de que la sincronización
  vuelve a funcionar.
- En **Conpro**, entra desde un puesto **Windows** y guarda algún formulario sin importancia (paso 8 de
  [Instalación en Conpro](./instalacion_conpro.md)).
- Prueba lo que se haya instalado en esa versión.
- Apunta la instalación en la hoja *Mezclas e instalaciones* y pon el número de instalación en el correo
  al cliente.
- Guarda las copias (`*.sql.gz`) unos días por si hiciera falta volver atrás.

---

## Si algo sale mal

| Qué ves | Qué significa | Qué hacer |
|---|---|---|
| Mr. Proper: *"Existen tablas que no son del tipo INNODB…"* | `v_accesomodulos` es una vista o hay tablas MyISAM | Contesta *No*, cierra Eneboo y haz el [paso 4](#paso-4-revisar-las-tablas-que-no-son-innodb). Contestar *No* para la regeneración: no se ha estropeado nada. |
| En el paso 6, una tabla de datos con MENOS registros | La regeneración ha perdido datos | **Para.** No dejes trabajar a nadie y consúltalo. La copia del paso 2 permite recuperarla. |
| `mysqldump: Got error: 1045: Access denied` | Contraseña equivocada, o estás conectando a `127.0.0.1` en vez de al servidor | Comprueba `H` (tiene que llevar `-h <ip del servidor>`). |
| `mysqldump: ... insufficient privileges to SHOW CREATE PROCEDURE` | Pasa en Conpro con `--routines` | Repite la copia sin `--routines` ni `--events`. |
| `./conteo_registros.sh` no hace nada o no existe | El script falta o se ha vaciado (`ls -l` muestra 0 bytes) | Vuelve a copiarlo de este repositorio y `chmod +x`. |
| El recuento sale con cifras de otra base de datos o *Unknown database* | `MYH` apunta a otro servidor | `export MYH=...` del servidor correcto ([paso 0.4](#04-las-variables-de-conexión)). |
| `Illegal mix of collations (utf8_general_ci…) and (utf8_unicode_ci…)` | Quedan tablas en `general_ci` | `CALL yb_post_instalacion(1)` y repite lo que fallaba. |
| `creaVistas`: *Table 'v_accesomodulos' already exists* | La regeneración la ha creado como tabla | `CALL yb_post_instalacion(1)` y vuelve a lanzar `creaVistas`. |
| `PROCEDURE ... yb_post_instalacion does not exist` | No se ha cargado el procedimiento | `mysql $H $BD < post_instalacion_collations.sql` |
| Has lanzado `CALL yb_post_instalacion(1)` dos veces | — | No pasa nada: si no hay nada que hacer, dice `NADA`. |
| Has cargado el paquete equivocado en una base de datos | Esa base de datos tiene ahora otra funcionalidad | Carga el paquete correcto y vuelve a regenerar (pasos 5 a 8). Si ya se ha trabajado con ella, consúltalo. |
| En la búsqueda de Eneboo no encuentra textos con acentos | En las bases de datos `utf8_bin`, "construccion" y "CONSTRUCCIÓN" son distintos | Es el comportamiento de siempre; las mayúsculas/minúsculas sí las encuentra. |

Si te sale algo que no está aquí: **para**, haz una captura y consúltalo antes de seguir.

---

### Más

- [Mayton](./index.md)
- [Instalación en Conpro (MySQL)](./instalacion_conpro.md)
- [FAQ Mayton](../faq/mayton/index.md)
- [Volver al Índice](../README.md)
