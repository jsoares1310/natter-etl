-- Executar no DuckDB em uma conexão de teste, com três insumos:
-- resumo_c: ano, fluxo, SH4, registros, kg_liquido, vl_fob, ausente.
-- agregados_d: etapa, ano, fluxo, SH4, registros, kg_liquido, vl_fob, metricas_nulas.
-- etapas_esperadas: uma coluna etapa VARCHAR, com uma linha por estágio obrigatório.
-- Fornecer essa lista independentemente de agregados_d e mantê-la no teste de falha.
-- Rodada DuckDB:
-- CREATE TEMP TABLE etapas_esperadas AS
-- SELECT unnest(['entrada', 'sh4', 'pais', 'municipio']) AS etapa;
-- Rodada com PostgreSQL: acrescentar 'postgresql' à lista acima.
-- Ano inteiro, fluxo e SH4 VARCHAR, contagens e somas inteiras exatas.
-- Produzir agregados independentes por etapa, somente para grupos com fatos.
-- Em cada saída do DuckDB: COUNT(*), SUM(KG_LIQUIDO), SUM(VL_FOB) e
-- COUNT(*) FILTER (WHERE KG_LIQUIDO IS NULL OR VL_FOB IS NULL).
-- Inserir a saída da consulta PostgreSQL abaixo como etapa 'postgresql'.
-- Ajustar os rótulos das etapas à ordem real se a ordem das junções mudar.

-- Consulta PostgreSQL de leitura. Descomentar e executar no PostgreSQL.
-- Os nomes das tabelas são os do escopo oficial. Confirmar as quatro
-- colunas físicas usadas abaixo e adaptar o SELECT à modelagem efetiva.
-- WITH fatos AS (
--     SELECT 'exportacao' AS fluxo, ano, sh4, kg_liquido, vl_fob FROM fato_exportacoes
--     UNION ALL
--     SELECT 'importacao', ano, sh4, kg_liquido, vl_fob FROM fato_importacoes
-- )
-- SELECT 'postgresql' AS etapa, ano, fluxo, sh4,
--        COUNT(*) AS registros,
--        SUM(kg_liquido) AS kg_liquido, SUM(vl_fob) AS vl_fob,
--        COUNT(*) FILTER (WHERE kg_liquido IS NULL OR vl_fob IS NULL) AS metricas_nulas
-- FROM fatos
-- GROUP BY ano, fluxo, sh4;

CREATE OR REPLACE TEMP VIEW qa_c_ref AS
SELECT ano, fluxo, SH4, COUNT(*) AS linhas,
       MIN(registros) AS registros, MIN(kg_liquido) AS kg_liquido,
       MIN(vl_fob) AS vl_fob, BOOL_OR(ausente) AS ausente
FROM resumo_c
GROUP BY ano, fluxo, SH4;

CREATE OR REPLACE TEMP VIEW qa_c_obs AS
SELECT etapa, ano, fluxo, SH4, COUNT(*) AS linhas,
       MIN(registros) AS registros, MIN(kg_liquido) AS kg_liquido,
       MIN(vl_fob) AS vl_fob, MIN(metricas_nulas) AS metricas_nulas
FROM agregados_d
GROUP BY etapa, ano, fluxo, SH4;

CREATE OR REPLACE TEMP VIEW qa_c_grade AS
SELECT ano, fluxo, SH4
FROM anos_esperados AS a
CROSS JOIN (VALUES ('exportacao'), ('importacao')) AS f(fluxo)
CROSS JOIN (VALUES ('1005'), ('1201'), ('5201')) AS p(SH4);

CREATE OR REPLACE TEMP VIEW qa_c_erros_etapas AS
SELECT NULL::VARCHAR AS etapa, COUNT(*) AS ocorrencias, 'lista_vazia' AS motivo
FROM etapas_esperadas
HAVING COUNT(*) = 0
UNION ALL
SELECT etapa, COUNT(*) AS ocorrencias,
       CASE WHEN etapa IS NULL OR trim(etapa) = '' OR etapa <> trim(etapa)
            THEN 'rotulo_invalido' ELSE 'etapa_duplicada' END AS motivo
FROM etapas_esperadas
GROUP BY etapa
HAVING etapa IS NULL OR trim(etapa) = '' OR etapa <> trim(etapa) OR COUNT(*) > 1;

CREATE OR REPLACE TEMP VIEW qa_c_etapas AS
SELECT DISTINCT etapa FROM etapas_esperadas
WHERE etapa IS NOT NULL AND trim(etapa) <> '' AND etapa = trim(etapa);

-- Conferir a referência por si só. A multiplicidade é examinada antes
-- de usar os valores de controle. MIN acima só tem efeito com uma linha.
CREATE OR REPLACE TEMP VIEW qa_c_erros_referencia AS
SELECT COALESCE(g.ano, r.ano) AS ano, COALESCE(g.fluxo, r.fluxo) AS fluxo,
       COALESCE(g.SH4, r.SH4) AS SH4, r.linhas,
       CASE WHEN g.ano IS NULL THEN 'extra_na_referencia'
            WHEN r.linhas IS NULL THEN 'ausente_na_referencia'
            WHEN r.linhas > 1 THEN 'duplicado_na_referencia'
            ELSE 'metricas_ou_ausencia_invalidas_na_referencia' END AS motivo
FROM qa_c_grade AS g
FULL OUTER JOIN qa_c_ref AS r USING (ano, fluxo, SH4)
WHERE g.ano IS NULL OR r.linhas IS DISTINCT FROM 1
   OR r.ausente IS NULL OR r.registros IS NULL OR r.kg_liquido IS NULL OR r.vl_fob IS NULL
   OR (r.ausente AND (r.registros <> 0 OR r.kg_liquido <> 0 OR r.vl_fob <> 0))
   OR (NOT r.ausente AND r.registros < 1);

-- Comparação por grupo e etapa. O FULL OUTER JOIN mantém grupos extras e
-- ausentes, inclusive etapas inesperadas e chaves incompletas na observação.
CREATE OR REPLACE TEMP VIEW qa_c_comparacao AS
WITH esperado AS (
    SELECT e.etapa, g.ano, g.fluxo, g.SH4, r.linhas,
           r.ausente, r.registros, r.kg_liquido, r.vl_fob
    FROM qa_c_etapas AS e CROSS JOIN qa_c_grade AS g
    LEFT JOIN qa_c_ref AS r USING (ano, fluxo, SH4)
)
SELECT COALESCE(c.etapa, d.etapa) AS etapa, COALESCE(c.ano, d.ano) AS ano,
       COALESCE(c.fluxo, d.fluxo) AS fluxo, COALESCE(c.SH4, d.SH4) AS SH4,
       c.registros AS registros_c, d.registros AS registros_d,
       c.kg_liquido AS kg_c, d.kg_liquido AS kg_d,
       c.vl_fob AS fob_c, d.vl_fob AS fob_d,
       d.linhas AS ocorrencias_d,
       c.etapa IS NULL AS fora_da_grade,
       COALESCE(d.linhas > 1, FALSE) AS duplicado,
       CASE
           WHEN c.etapa IS NULL THEN 'extra'
           WHEN c.linhas IS DISTINCT FROM 1 THEN 'referencia_invalida'
           WHEN d.linhas > 1 THEN 'duplicado'
           WHEN c.ausente AND d.linhas IS NULL THEN 'ausencia_esperada'
           WHEN c.ausente THEN 'extra_em_grupo_declarado_ausente'
           WHEN d.linhas IS NULL THEN 'ausente'
           WHEN c.registros IS DISTINCT FROM d.registros
             OR c.kg_liquido IS DISTINCT FROM d.kg_liquido
             OR c.vl_fob IS DISTINCT FROM d.vl_fob
             OR d.metricas_nulas IS DISTINCT FROM 0 THEN 'metricas_divergentes'
           ELSE 'ok'
       END AS resultado
FROM esperado AS c
FULL OUTER JOIN qa_c_obs AS d USING (etapa, ano, fluxo, SH4);

-- No arquivo de referência, conferir também que linhas_com_chave_vazia,
-- kg_invalidos e fob_invalidos são zero antes de projetar as colunas acima.
-- Aprovação exige zero linhas nas três consultas de exceção abaixo.

