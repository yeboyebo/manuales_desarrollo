#!/bin/bash
# Despliegue de pinebooapi en el servidor de vbarba (ubuntu-server, /var/www/web/<app>_api_dockerhub).
# Uso: bash desplegar.sh <tag>   (tag = commit de la imagen en Docker Hub, el github.sha del workflow)
#      bash desplegar.sh         (sin tag NO descarga: recrea el contenedor con la :latest local,
#                                 p. ej. tras cambiar el .env)
#
# Cambios 02-12-2026 sobre el desplegar.sh anterior (guardado como desplegar.sh.bak):
#  - docker sin sudo (usuario está en el grupo docker) y login solo si el pull falla por credenciales
#  - funciona aunque se lance desde otra carpeta (cd a la del script, donde está el .env)
#  - comprueba espacio libre antes de descargar
#  - no borra el contenedor en marcha hasta tener la imagen nueva descargada
#  - avisa si otro contenedor ocupa el puerto (no lo toca)
#  - guarda la imagen en marcha como :anterior y vuelve a ella sola si la nueva no arranca
#  - copia el yebo.log del contenedor viejo al host antes de borrarlo
#  - al terminar deja solo las imágenes actual y anterior DE ESTE REPO (había ~80 imágenes, 330 GB);
#    no toca imágenes ni contenedores de las otras APIs ni de Olula
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

# ---- Configuración (lo único que cambia entre vbarba, barnaplant, ebro y arribascash) ----
TAG="${1:-}"
REPO="yeboyebohub/pinebooapi_vbarba"
CONTAINER="pinebooapi_vbarba"
PUERTO=8001
VOLUMEN="/home/usuario/cabreraImg:/static/images"   # vacío = sin volumen
DIR_LOGS="/home/usuario/logs_pinebooapi/$CONTAINER"
MIN_LIBRE_GB=15          # una imagen ocupa ~5 GB
ESPERA_ARRANQUE=180      # segundos para que la API responda
# ------------------------------------------------------------------------------------------

if docker info >/dev/null 2>&1; then DOCKER="docker"; else DOCKER="sudo docker"; fi

libre_gb() { df --output=avail -BG /var/lib/docker | tail -1 | tr -dc '0-9'; }
existe_contenedor() { $DOCKER inspect "$CONTAINER" >/dev/null 2>&1; }
id_imagen() { $DOCKER image inspect -f '{{.Id}}' "$1" 2>/dev/null || true; }

limpiar_imagenes() {
    # Deja solo :latest y :anterior de $REPO. Solo borra etiquetas de este repo.
    local id_actual id_anterior ref id
    id_actual=$(id_imagen "$REPO:latest")
    id_anterior=$(id_imagen "$REPO:anterior")
    if [ -z "$id_anterior" ]; then
        # Primer uso: se conserva como :anterior la más reciente distinta de la actual
        id_anterior=$($DOCKER images --no-trunc "$REPO" --format '{{.ID}}' | grep -vx "$id_actual" | head -1 || true)
        if [ -n "$id_anterior" ]; then
            $DOCKER tag "$id_anterior" "$REPO:anterior"
            echo "   sin :anterior; se conserva ${id_anterior:7:12} como :anterior"
        fi
    fi
    $DOCKER images --no-trunc "$REPO" --format '{{.Repository}}:{{.Tag}} {{.ID}}' | while read -r ref id; do
        if [ "$id" != "$id_actual" ] && [ "$id" != "$id_anterior" ]; then
            echo "   borrando $ref"
            $DOCKER rmi "$ref" >/dev/null || true
        fi
    done
    $DOCKER image prune -f >/dev/null   # solo imágenes colgantes (<none>), no las de otros servicios
}

lanzar() {
    local vol=()
    [ -n "$VOLUMEN" ] && vol=(-v "$VOLUMEN")
    $DOCKER run --name "$CONTAINER" \
        -p "$PUERTO":8000 \
        --dns=8.8.8.8 --dns=1.1.1.1 \
        --env-file .env \
        --restart always \
        --privileged \
        "${vol[@]}" \
        -dt "$1" \
        /bin/bash -c "python3 /src/app/manage.py runserver 0.0.0.0:8000 --noreload" >/dev/null
}

arranca_bien() {
    # OK cuando el contenedor está en marcha y la API contesta algo por HTTP (aunque sea 404/401)
    local t=0 estado codigo
    while [ $t -lt $ESPERA_ARRANQUE ]; do
        sleep 5; t=$((t + 5))
        estado=$($DOCKER inspect -f '{{.State.Status}}' "$CONTAINER" 2>/dev/null || echo missing)
        [ "$estado" = running ] || continue
        codigo=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://localhost:$PUERTO/" || true)
        if [ -n "$codigo" ] && [ "$codigo" != "000" ]; then echo "   responde HTTP $codigo en ${t}s"; return 0; fi
    done
    return 1
}

echo "📦 Desplegando $REPO:${TAG:-latest} en el puerto $PUERTO"
[ -f .env ] || { echo "❌ No hay .env en $(pwd)"; exit 1; }

# 1. ¿Otro contenedor ocupa el puerto? (no se toca: que lo revise una persona)
otro=$($DOCKER ps -a --filter "publish=$PUERTO" --format '{{.Names}}' | grep -vx "$CONTAINER" || true)
if [ -n "$otro" ]; then
    echo "❌ El puerto $PUERTO lo publica otro contenedor: $otro. Revisar antes de desplegar."
    exit 1
fi

# 2. Espacio en disco
echo "💾 Espacio libre: $(libre_gb) GB"
if [ -n "$TAG" ] && [ "$(libre_gb)" -lt "$MIN_LIBRE_GB" ]; then
    echo "🧹 Menos de $MIN_LIBRE_GB GB libres: limpiando imágenes antiguas de $REPO..."
    limpiar_imagenes
    echo "💾 Espacio libre tras limpiar: $(libre_gb) GB"
    if [ "$(libre_gb)" -lt "$MIN_LIBRE_GB" ]; then
        echo "❌ Sigue sin haber espacio. No se toca el contenedor en marcha."
        exit 1
    fi
fi

# 3. Descargar la nueva (el contenedor en marcha sigue dando servicio)
if [ -n "$TAG" ]; then
    echo "⬇️  Descargando $REPO:$TAG..."
    if ! $DOCKER pull "$REPO:$TAG"; then
        echo "🔐 Falló la descarga; probando a autenticar en Docker Hub..."
        $DOCKER login || { echo "❌ Error al hacer login en Docker Hub"; exit 1; }
        $DOCKER pull "$REPO:$TAG"
    fi
    # Guardar la imagen en marcha como :anterior (solo con tag; sin tag se relanza la misma)
    if existe_contenedor; then
        img_en_marcha=$($DOCKER inspect -f '{{.Image}}' "$CONTAINER")
        if [ "$img_en_marcha" != "$(id_imagen "$REPO:$TAG")" ]; then
            $DOCKER tag "$img_en_marcha" "$REPO:anterior"
            echo "🏷  Imagen en marcha guardada como :anterior (${img_en_marcha:7:12})"
        fi
    fi
    $DOCKER tag "$REPO:$TAG" "$REPO:latest"
fi

# 4. Guardar el log del contenedor viejo y borrarlo
if existe_contenedor; then
    mkdir -p "$DIR_LOGS"
    marca=$(date +%Y%m%d_%H%M)
    if $DOCKER cp "$CONTAINER:/src/app/logs/yebo.log" "$DIR_LOGS/yebo_$marca.log" 2>/dev/null; then
        echo "📝 Log anterior en $DIR_LOGS/yebo_$marca.log"
    fi
    ls -1t "$DIR_LOGS"/yebo_*.log 2>/dev/null | tail -n +11 | xargs -r rm -f || true   # guarda los 10 últimos
    echo "🧹 Eliminando contenedor anterior..."
    $DOCKER rm -f "$CONTAINER" >/dev/null
fi

# 5. Lanzar y comprobar
echo "🚀 Iniciando nuevo contenedor..."
lanzar "$REPO:latest"
if arranca_bien; then
    echo "✅ '$CONTAINER' desplegado con $REPO:${TAG:-latest}"
else
    echo "❌ La imagen nueva no responde en ${ESPERA_ARRANQUE}s. Últimas líneas de su log:"
    $DOCKER logs --tail 30 "$CONTAINER" 2>&1 || true
    if [ -n "$TAG" ] && [ -n "$(id_imagen "$REPO:anterior")" ]; then
        echo "↩️  Volviendo a la imagen anterior..."
        $DOCKER rm -f "$CONTAINER" >/dev/null
        $DOCKER tag "$REPO:anterior" "$REPO:latest"
        lanzar "$REPO:latest"
        if arranca_bien; then
            echo "✅ Restaurada la imagen anterior. $REPO:$TAG queda descargada para revisarla."
        else
            echo "❌ Tampoco responde la anterior: revisar a mano (BD, .env, docker logs $CONTAINER)."
        fi
    fi
    exit 1
fi

# 6. Limpieza: solo actual y anterior de este repo
if [ -n "$TAG" ]; then
    echo "🧹 Limpiando imágenes antiguas de $REPO (se quedan actual y anterior)..."
    limpiar_imagenes
    echo "💾 Espacio libre: $(libre_gb) GB"
fi
