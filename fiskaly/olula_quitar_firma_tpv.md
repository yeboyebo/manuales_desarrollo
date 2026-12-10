# Olula: quitar la firma Veri*Factu de una app con TPV

Para que una app de Olula con TPV deje de firmar con Fiskaly hacen falta **dos cambios**:

1. El plugin `estado_expedicion_factura` a **`basico`** en el manifiesto de la app.
2. `empresa.tiposuministroaeat = 'Emision'` en la BD.

Con `inactivo` (como Almafiber) el TPV deja de funcionar.

Caso real (Nadia, diciembre de 2026): facturas atascadas en la cola de firma por falta de código postal del cliente genérico y por rectificativas de facturas sin firmar. Se decidió que Nadia solo marque las facturas como emitidas, sin Veri*Factu (la obligación está aplazada al 06-10-2028).

## Variantes del plugin y por qué `inactivo` no vale con TPV

Ninguna de las dos variantes firma. Se diferencian en cómo leen el estado de una factura que ya existe, y el TPV necesita saber si la venta sigue en borrador.

| Variante | Guarda en `facturascli.estado_firma` | Lee una factura existente como | Apps |
| --- | --- | --- | --- |
| `firma` / `emision` | Borrador → Pte.Firma → Firmado | Su estado real | Con Veri*Factu |
| `basico` | Borrador → Emitida | Lo que diga la columna; valores antiguos (Firmado, Pte.Firma…) como emitida | Nadia, Guanabana, Dulce Bebé |
| `inactivo` | Nada | Siempre `PRE_VERIFACTU` | Almafiber, Sanhigia, vbarba |

El TPV vuelve a leer la venta en cada línea, pago o cambio de cliente y exige que siga en borrador (`comandos/tpv/venta/dominio.py`):

```python
if venta.expedicion.estado != EstadoExpedicion.BORRADOR:
    raise ErrorVentaEmitida(venta)
```

Con `inactivo` la venta recién creada se lee como `PRE_VERIFACTU` y al añadir la primera línea sale **"La venta #D1/… ya está emitida"**. `inactivo` está pensado para BD sin la columna `estado_firma` y sin TPV.

`factura_simplificada` se deja como esté: solo lee y escribe la columna `facturascli.simplificada`. El TPV decide si una venta es simplificada por la serie (`series.simplificada`), no por el plugin.

## Pasos

1. **Manifiesto de la app** (`olula_servidor`, rama nueva desde `main`): en `apps/<app>/manifiesto.yaml`, cambiar `estado_expedicion_factura: firma` por `basico`, con un comentario del motivo.
2. **Comprobar el manifiesto**: `make manifiesto-comprobar app=<app>` debe dar "manifiestos al día".
3. **Comprobar la base de la rama**: si la app en producción corre una imagen antigua, `main` puede pedir columnas que su BD no tiene (en Nadia, `empresa.limitevtapormenor`). Hacer la rama desde el commit desplegado o crear antes esas columnas.
4. **Desplegar** la imagen de la app.
5. **Cambiar las empresas** en la BD de producción, con copia antes:

    ```sql
    CREATE TABLE zz_bak_empresa_AAAAMMDD AS SELECT id, nombre, tiposuministroaeat FROM empresa;
    UPDATE empresa SET tiposuministroaeat = 'Emision' WHERE id IN (<ids de las empresas>);
    ```

    El suscriptor `ventas.firma_fiscal_factura.solicitar_firma.suscriptor` solo mira este campo: con `'Veri*Factu'` sigue intentando firmar aunque el plugin esté en `basico`. `'Emision'` no tiene lógica propia; solo deja de ser Veri*Factu.
6. **Eventos atascados**: los de firma que quedaron en `Dead` se dejan así; ya no hay que firmarlos.

Si la empresa firma también desde Eneboo con la extensión verifactu, ese lado lee el mismo campo y dejará de firmar. Confirmarlo con el cliente.

## Prueba en local

La prueba se hace sobre una copia de la BD de producción, con Fiskaly cortado **antes** de arrancar la API.

1. **Copia de la BD**: `pg_dump -Fc` de producción (con un usuario que pueda leer todas las secuencias) y `pg_restore --no-owner --no-privileges` en una BD local, por ejemplo `nadia_pruebas`.
2. **Cortar Fiskaly y la cola** en la copia:

    ```sql
    UPDATE empresa SET url_fiskaly = 'http://127.0.0.1:9', api_key_fiskaly = NULL, token_fiskaly = NULL;
    UPDATE flcolas SET estado = 'Dead' WHERE estado IN ('Pendiente', 'En curso');
    ```

    El API Secret no está en la BD: Olula lo lee de la variable `API_SECRET_FISKALY_<id empresa>`. Sin ella en el `.env` local, la firma falla con "No existe configuración" sin salir a Internet.
3. **API**: en `olula_servidor/.env`, `BD_NOMBRE=<copia>`; arrancar con `make dev app=<app>` (puerto 5000). Sin `MONITOR_URL` los errores no llegan al Grafana de producción.
4. **Front**: `cd quimera-olula/apps/<app> && pnpm dev`, con `quimera-olula` en `main`. Se entra con los usuarios de producción; si hace falta, `UPDATE usuarios SET password = md5('...')` solo en la copia.

| Prueba | Con `main` y Veri*Factu | Con la rama y `Emision` |
| --- | --- | --- |
| Venta TPV sin cliente | Evento de firma en `Dead` | `Emitida`, `simplificada = true`, sin evento de firma |
| Venta TPV con cliente | — | `Emitida`, `simplificada = false` (serie DL en Nadia) |
| Devolución de una no firmada | — | Rectificativa `Emitida`, sin error de rectificada |
| Devolución de una `Firmado` | — | Rectificativa `Emitida`: lee bien las firmadas antiguas |

Tras cada prueba:

```sql
SELECT id, idcola, estado, left(datos_error::text,120) FROM flcolas ORDER BY id DESC LIMIT 10;
SELECT idfactura, codigo, codserie, estado_firma, simplificada, total FROM facturascli ORDER BY idfactura DESC LIMIT 4;
```

En el TPV se cobra con **P. Efectivo** / **P. Tarjeta** y se emite con **Emitir**; la devolución, desde una venta nueva con **Devolución** y el código de la venta original.

## Problemas encontrados

| Síntoma | Causa | Solución |
| --- | --- | --- |
| TPV: "La venta #… ya está emitida" al añadir línea | Plugin en `inactivo` | Usar `basico`; borrar la venta abierta creada con `inactivo` |
| Siguen llegando errores de firma a la cola | `empresa.tiposuministroaeat` sigue en `'Veri*Factu'` | Ponerlo a `'Emision'` |
| `UndefinedColumn: empresa.limitevtapormenor` al vender | `main` lee una columna del módulo oficial de Eneboo (06-11-2026) sin migración en Olula | Crearla (`numeric(10,2)`) o regenerar la BD con Eneboo |
| Regenerar en Eneboo: "no se puede eliminar restricción empresa_pkey" | Claves ajenas de tablas de Olula (`emp_turnos`, `emp_calendarios`, `emp_centrostrabajo`) | Guardar su definición con `pg_get_constraintdef`, quitarlas, regenerar y recrearlas |
| `pg_dump`: permission denied for sequence | El usuario no puede leer alguna secuencia | Usar otro usuario o excluir la tabla con `-T` |
| `pg_restore`: cientos de errores "no existe el rol" | Son los `GRANT` a usuarios de producción | Restaurar con `--no-privileges`; los datos están bien |

### Más

  * [Volver al índice de Fiskaly](./index.md)
