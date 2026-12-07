-- =====================================================================
-- Diagnostico de collations en las BDs de Eneboo del servidor (solo SELECT)
-- Lanzar una vez en cada servidor de Mayton (Principal, Segundo, Tercero).
--
-- Una BD necesita yb_post_instalacion (post_instalacion_collations.sql) si
-- mezcla tablas utf8_unicode_ci y utf8_general_ci (Eneboo crea las tablas
-- nuevas con CHARACTER SET utf8 sin COLLATE -> general_ci): esas mezclas
-- dan "Illegal mix of collations" en joins y vistas.
-- Las utf8_bin y latin1 son normales (las crea Eneboo asi) y no cuentan.
-- =====================================================================

-- 1. Resumen por BD: collation por defecto, tablas en general_ci y si necesita el arreglo
SELECT s.schema_name AS bd,
       @@version AS version_servidor,
       s.default_collation_name AS collation_bd,
       SUM(t.table_collation IN ('utf8_unicode_ci', 'utf8mb3_unicode_ci')) AS tablas_unicode,
       SUM(t.table_collation IN ('utf8_general_ci', 'utf8mb3_general_ci')) AS tablas_general,
       SUM(t.table_collation IN ('utf8_bin', 'utf8mb3_bin')) AS tablas_bin,
       SUM(t.table_collation NOT IN ('utf8_unicode_ci', 'utf8mb3_unicode_ci', 'utf8_general_ci', 'utf8mb3_general_ci', 'utf8_bin', 'utf8mb3_bin')) AS tablas_otras,
       -- Mezcla = en la misma BD hay tablas utf8 unicode_ci y general_ci (la collation por defecto de la BD
       -- da igual: en Mayton casi todas son latin1_swedish_ci con las tablas en utf8)
       CASE
         WHEN SUM(t.table_collation IN ('utf8_unicode_ci', 'utf8mb3_unicode_ci')) > 0
              AND SUM(t.table_collation IN ('utf8_general_ci', 'utf8mb3_general_ci')) > 0 THEN 'SI'
         ELSE 'no'
       END AS necesita_arreglo
FROM information_schema.schemata s
JOIN information_schema.tables t
  ON t.table_schema = s.schema_name AND t.table_type = 'BASE TABLE'
WHERE s.schema_name NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys')
GROUP BY s.schema_name, s.default_collation_name
ORDER BY s.schema_name;

-- 2. v_accesomodulos: debe ser VIEW. Si es BASE TABLE, la regeneracion la creo como tabla
--    y hay que borrarla y lanzar creaVistas (lo hace yb_post_instalacion)
SELECT table_schema AS bd, table_type AS tipo_v_accesomodulos
FROM information_schema.tables
WHERE table_name = 'v_accesomodulos'
ORDER BY table_schema;

-- 3. Si el procedimiento yb_post_instalacion ya existe en cada BD
SELECT routine_schema AS bd, routine_name, created
FROM information_schema.routines
WHERE routine_name = 'yb_post_instalacion'
ORDER BY routine_schema;
