# Desplegar pinebooapi en el servidor de vbarba

En el servidor de vbarba hay 4 APIs pinebooapi. Las 4 se despliegan con el mismo script, `desplegar.sh <sha>`, lanzado desde la carpeta de cada una. El sha es el commit de la rama de producción, que es también la etiqueta de la imagen en Docker Hub.

Servidor: `ssh -p 2220 usuario@ddns-arribas-cabrera.synology.me`

| API | Carpeta | Contenedor | Puerto |
| --- | --- | --- | --- |
| vbarba (Cabrera) | `/var/www/web/vbarba_api_dockerhub` | `pinebooapi_vbarba` | 8001 |
| barnaplant | `/var/www/web/barnaplant_api_dockerhub` | `pinebooapi_barnaplant` | 8006 |
| arribascash | `/var/www/web/arribash_api_dockerhub` | `pinebooapi_arribascash` | 8008 |
| ebro | `/var/www/web/ebro_api_dockerhub` | `pinebooapi_ebro` | 8009 |

En el mismo servidor también corren los contenedores de Olula (`olula_vbarba_*`, puertos 8002-8005). El script no los toca.

## 1. Antes de empezar

* **La imagen tiene que estar en Docker Hub.** Comprueba en GitHub Actions que el workflow de la rama de producción (por ejemplo `Vbarba_Produccion`) ha terminado en verde. Si la imagen no está, el script falla al descargarla y no toca nada.
* **Usa el sha completo** del commit (40 caracteres), no el abreviado.
* **Haz todo en una sola sesión SSH.** Si abres muchas conexiones seguidas, se bloquea la IP de la oficina unos 10 minutos. Si te pasa, espera sin reintentar.
* **No uses sudo.** `usuario` está en el grupo `docker` y ya tiene sesión iniciada en Docker Hub.

## 2. Desplegar

```
cd /var/www/web/vbarba_api_dockerhub
nohup bash desplegar.sh <sha> > ~/desplegar_vbarba.log 2>&1 & tail -f ~/desplegar_vbarba.log
```

Para otra API, cambia la carpeta y el nombre del log.

* Lánzalo **siempre con `nohup`**. Si se corta la sesión SSH a mitad, el script termina igualmente. Sin `nohup` podría morir justo después de borrar el contenedor viejo, y la API se quedaría caída.
* Puedes salir del `tail` con **Ctrl+C**. El despliegue sigue.
* Sin sha (`bash desplegar.sh`), no descarga nada: recrea el contenedor con la imagen `:latest` que ya hay. Sirve, por ejemplo, después de cambiar el `.env`.

## 3. Qué hace el script

1. Avisa y se para si otro contenedor ocupa el puerto de la API.
2. Comprueba que haya al menos 15 GB libres.
3. Descarga la imagen nueva mientras la API actual sigue dando servicio.
4. Guarda la imagen que está en marcha como `:anterior`.
5. Copia el `yebo.log` del contenedor viejo a `~/logs_pinebooapi/<contenedor>/` (guarda los 10 últimos) y borra el contenedor viejo.
6. Arranca el nuevo y espera hasta 180 s a que la API responda por HTTP.
7. **Si la nueva no responde, vuelve sola a la imagen `:anterior`.**
8. Borra las imágenes viejas de **esa** API y deja solo la actual y la anterior.

Si ha ido bien, el log termina así:

```
🚀 Iniciando nuevo contenedor...
   responde HTTP 302 en 5s
✅ 'pinebooapi_vbarba' desplegado con yeboyebohub/pinebooapi_vbarba:<sha>
🧹 Limpiando imágenes antiguas de yeboyebohub/pinebooapi_vbarba (se quedan actual y anterior)...
💾 Espacio libre: ... GB
```

Que la API responda HTTP 302 solo indica que el servidor está levantado. Después prueba la app de verdad.

## 4. Mejoras respecto al script anterior

El 02-12-2026 se cambió el `desplegar.sh` de las 4 APIs. El de antes quedó como `desplegar.sh.bak` en cada carpeta.

| Antes | Ahora | Por qué |
| --- | --- | --- |
| Nunca borraba imágenes. En vbarba había 26 imágenes de unos 5 GB y en el servidor 330 GB recuperables | Al terminar deja solo la actual y la anterior de esa API | El disco se iba llenando con cada despliegue. El primer despliegue nuevo de vbarba liberó unos 120 GB |
| Si la imagen nueva no arrancaba, la API se quedaba caída | Guarda la imagen en marcha como `:anterior` y vuelve a ella sola si la nueva no responde | Un despliegue fallido ya no deja al cliente sin servicio |
| No comprobaba nada después de lanzar | Espera hasta 180 s a que la API responda por HTTP | Se sabe en el momento si el despliegue ha ido bien |
| `sudo docker` y `docker login` en cada despliegue, pidiendo la contraseña | `docker` sin sudo (`usuario` está en el grupo `docker`). Solo hace login si falla la descarga | Se puede lanzar con `nohup` sin que se pare a preguntar nada |
| Usaba el `.env` de la carpeta desde la que se lanzaba | Siempre usa el `.env` de la carpeta del script | Lanzado desde otro sitio fallaba o cogía otro `.env` |
| El `yebo.log` se perdía al borrar el contenedor | Lo copia a `~/logs_pinebooapi/<contenedor>/` antes de borrarlo (guarda los 10 últimos) | Para poder revisar después qué pasó con la versión anterior |
| No miraba el espacio en disco | Si quedan menos de 15 GB libres, no despliega | Con el disco lleno, el contenedor nuevo se queda reiniciándose en bucle (pasó en otro cliente) |
| No miraba si el puerto estaba ocupado | Si otro contenedor publica el puerto, avisa y se para | Un contenedor viejo en el puerto deja el nuevo sin arrancar (pasó en Monterelax) |
| `--expose 8001` (no hacía nada: el contenedor escucha en el 8000) | Quitado | Limpieza |

Lo demás no cambia: mismas opciones de `docker run` (`--privileged`, DNS, volumen `cabreraImg` en vbarba y ebro, `runserver`), mismo nombre de contenedor y mismo puerto.

## 5. Problemas frecuentes

| Mensaje | Causa | Qué hacer |
| --- | --- | --- |
| `unauthorized: incorrect username or password` y `Cannot perform an interactive login from a non TTY device` | Han caducado las credenciales de Docker Hub de `usuario` | Ejecuta `docker login -u yeboyebohub` (sin nohup) y vuelve a lanzar |
| `manifest unknown` / `not found` al descargar | La imagen aún no está en Docker Hub | Espera a que termine el workflow |
| `El puerto XXXX lo publica otro contenedor` | Hay un contenedor viejo o con otro nombre en ese puerto | Míralo con `docker ps -a`. No lo borres sin hablarlo |
| `La imagen nueva no responde` | La imagen nueva falla al arrancar | El script ya ha vuelto a la anterior. Revisa el log que muestra y `docker logs <contenedor>` |
| `ssh: connect to host ... Connection timed out` | La IP de la oficina está bloqueada | Espera 10-15 minutos sin reintentar |

### Volver a la versión anterior a mano

Si la nueva arranca pero falla en uso, vuelve a desplegar el sha anterior con `bash desplegar.sh <sha anterior>`. La imagen sigue en el servidor y no hace falta descargarla. Los shas disponibles salen con:

```
docker images yeboyebohub/pinebooapi_vbarba
```

### Ver el log de la API

```
docker exec -it pinebooapi_vbarba tail -n 100 app/logs/yebo.log
```

## 6. Reglas

* No borres imágenes ni contenedores a mano. Tampoco lances `docker system prune` ni `docker container prune`: el servidor es compartido con Olula y con las otras APIs.
* No edites `desplegar.sh` en el servidor. Las 4 copias son iguales salvo el bloque de configuración del principio (`REPO`, `CONTAINER`, `PUERTO`, `VOLUMEN`). La de referencia está en [desplegar.sh](./desplegar.sh). La versión anterior de cada script quedó como `desplegar.sh.bak` en su carpeta.
