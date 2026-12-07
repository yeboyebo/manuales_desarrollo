#!/bin/bash
# Cuenta exacta de registros de todas las tablas de una BD (solo SELECT).
# Uso:
#   ./conteo_registros.sh <bd> antes      -> antes de regenerar
#   ./conteo_registros.sh <bd> despues    -> despues de regenerar (y compara con "antes")
# Lee host/usuario de las variables MYH (por defecto el servidor Principal de Mayton).
# Pide la contrasena una sola vez.

BD="$1"
FASE="$2"
MYH="${MYH:--h 192.168.0.217 -P 3306 -u infosialadmin}"

if [ -z "$BD" ] || { [ "$FASE" != "antes" ] && [ "$FASE" != "despues" ]; }; then
    echo "Uso: $0 <bd> antes|despues"
    exit 1
fi

read -s -p "Contrasena MySQL: " PASS; echo
export MYSQL_PWD="$PASS"

SALIDA="conteo_${BD}_${FASE}.tsv"

# Genera una consulta UNION ALL con un COUNT(*) por tabla (sin vistas) y la ejecuta
mysql $MYH -N -B "$BD" -e "SET SESSION group_concat_max_len = 10000000;
SELECT GROUP_CONCAT(CONCAT('SELECT ''', table_name, ''' AS tabla, COUNT(*) AS n FROM \`', table_name, '\`') ORDER BY table_name SEPARATOR ' UNION ALL ')
FROM information_schema.tables WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE'" > /tmp/conteo_$$.sql || exit 1

mysql $MYH -N -B "$BD" < /tmp/conteo_$$.sql | LC_ALL=C sort > "$SALIDA" || exit 1
rm -f /tmp/conteo_$$.sql
unset MYSQL_PWD

echo "Tablas contadas: $(wc -l < "$SALIDA")  -> $SALIDA"
echo "Registros totales: $(awk -F'\t' '{s+=$2} END {print s}' "$SALIDA")"

if [ "$FASE" = "despues" ]; then
    ANTES="conteo_${BD}_antes.tsv"
    if [ ! -f "$ANTES" ]; then
        echo "No existe $ANTES: no se puede comparar"
        exit 0
    fi
    echo
    echo "=== Tablas con MENOS registros que antes (revisar) ==="
    LC_ALL=C join -t $'\t' -a1 -e 'NO_EXISTE' -o 0,1.2,2.2 "$ANTES" "$SALIDA" | awk -F'\t' '$3=="NO_EXISTE" || $3+0 < $2+0 {printf "%-40s antes=%s despues=%s\n", $1, $2, $3; n++} END {if (!n) print "(ninguna)"}'
    echo
    echo "=== Tablas con mas registros que antes (normal si alguien trabaja o tablas nuevas) ==="
    LC_ALL=C join -t $'\t' -a2 -e '0' -o 0,1.2,2.2 "$ANTES" "$SALIDA" | awk -F'\t' '$3+0 > $2+0 {printf "%-40s antes=%s despues=%s\n", $1, $2, $3; n++} END {if (!n) print "(ninguna)"}'
fi
