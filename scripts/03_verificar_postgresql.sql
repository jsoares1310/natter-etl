\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

SELECT current_database() AS banco, current_setting('transaction_read_only') AS somente_leitura;
SELECT current_database() = 'natter_etl' AS banco_correto \gset
\if :banco_correto
\else
    \echo Execute este roteiro no banco dedicado natter_etl.
    ROLLBACK;
    \quit
\endif

\echo === Tabelas e cardinalidades ===
WITH contagens (tabela, esperado, observado) AS (
    SELECT 'dim_ncm', 1274, count(*) FROM public.dim_ncm
    UNION ALL SELECT 'dim_paises', 281, count(*) FROM public.dim_paises
    UNION ALL SELECT 'dim_municipios', 5570, count(*) FROM public.dim_municipios
    UNION ALL SELECT 'fato_exportacoes', 169944, count(*) FROM public.fato_exportacoes
    UNION ALL SELECT 'fato_importacoes', 6629, count(*) FROM public.fato_importacoes
)
SELECT *, observado = esperado AS ok FROM contagens ORDER BY tabela;

\echo === Tipos, nulabilidade e restrições instaladas ===
SELECT table_name, column_name, data_type, character_maximum_length, is_nullable
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name IN ('dim_ncm', 'dim_paises', 'dim_municipios',
                     'fato_exportacoes', 'fato_importacoes')
ORDER BY table_name, ordinal_position;

SELECT t.relname AS tabela, c.conname AS restricao,
       pg_get_constraintdef(c.oid) AS definicao, c.convalidated AS validada
FROM pg_constraint AS c
JOIN pg_class AS t ON t.oid = c.conrelid
JOIN pg_namespace AS n ON n.oid = t.relnamespace
WHERE n.nspname = 'public' AND c.contype IN ('p', 'f', 'c')
  AND t.relname IN ('dim_ncm', 'dim_paises', 'dim_municipios',
                   'fato_exportacoes', 'fato_importacoes')
ORDER BY tabela, c.contype, restricao;

\echo === Codigos especiais e produtos ===
SELECT co_pais, nome_pais FROM public.dim_paises WHERE co_pais = '000';
SELECT co_mun_geo, nome_municipio, sg_uf FROM public.dim_municipios
WHERE co_mun_geo IN ('9300000', '9999999') ORDER BY co_mun_geo;
SELECT co_sh4, descricao FROM public.dim_ncm
WHERE co_sh4 IN ('1005', '1201', '5201') ORDER BY co_sh4;

\echo === Integridade observada nos fatos ===
WITH fatos AS (
    SELECT 'exportacao' AS fluxo, * FROM public.fato_exportacoes
    UNION ALL
    SELECT 'importacao' AS fluxo, * FROM public.fato_importacoes
)
SELECT f.fluxo, count(*) AS fatos,
       count(*) - count(DISTINCT (f.ano, f.mes, f.sh4, f.co_pais, f.co_mun)) AS chaves_repetidas,
       count(*) FILTER (WHERE p.co_sh4 IS NULL) AS orfaos_sh4,
       count(*) FILTER (WHERE pa.co_pais IS NULL) AS orfaos_pais,
       count(*) FILTER (WHERE m.co_mun_geo IS NULL) AS orfaos_municipio,
       count(*) FILTER (WHERE f.kg_liquido IS NULL OR f.vl_fob IS NULL) AS medidas_nulas,
       count(*) FILTER (WHERE f.ano NOT BETWEEN 2010 AND 2026
                          OR f.mes NOT BETWEEN 1 AND 12
                          OR (f.ano = 2026 AND f.mes > 10)
                          OR f.sh4 NOT IN ('1005', '1201', '5201')) AS fora_do_recorte
FROM fatos AS f
LEFT JOIN public.dim_ncm AS p ON p.co_sh4 = f.sh4
LEFT JOIN public.dim_paises AS pa ON pa.co_pais = f.co_pais
LEFT JOIN public.dim_municipios AS m ON m.co_mun_geo = f.co_mun
GROUP BY f.fluxo ORDER BY f.fluxo;

\echo === Medidas por ano, fluxo e SH4 ===
WITH fatos AS (
    SELECT 'exportacao' AS fluxo, ano, sh4, kg_liquido, vl_fob FROM public.fato_exportacoes
    UNION ALL
    SELECT 'importacao', ano, sh4, kg_liquido, vl_fob FROM public.fato_importacoes
)
SELECT ano, fluxo, sh4, count(*) AS registros, sum(kg_liquido) AS kg_liquido,
       sum(vl_fob) AS vl_fob
FROM fatos GROUP BY ano, fluxo, sh4 ORDER BY ano, fluxo, sh4;

\echo === Totais por fluxo versus referencia do bloco C ===
WITH fatos AS (
    SELECT 'exportacao' AS fluxo, ano, sh4, kg_liquido, vl_fob FROM public.fato_exportacoes
    UNION ALL
    SELECT 'importacao', ano, sh4, kg_liquido, vl_fob FROM public.fato_importacoes
), observado AS (
    SELECT fluxo, count(DISTINCT (ano, sh4)) AS grupos, count(*) AS registros,
           sum(kg_liquido) AS kg_liquido, sum(vl_fob) AS vl_fob
    FROM fatos GROUP BY fluxo
), esperado (fluxo, grupos, registros, kg_liquido, vl_fob) AS (
    VALUES ('exportacao', 51, 169944, 1695904346932, 661902630307),
           ('importacao', 51, 6629, 31894135702, 8192417010)
)
SELECT e.fluxo, o.grupos, o.registros, o.kg_liquido, o.vl_fob,
       (o.grupos, o.registros, o.kg_liquido, o.vl_fob)
       IS NOT DISTINCT FROM (e.grupos, e.registros, e.kg_liquido, e.vl_fob) AS ok
FROM esperado AS e LEFT JOIN observado AS o USING (fluxo)
ORDER BY e.fluxo;

COMMIT;
