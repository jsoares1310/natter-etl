"""Valida as junções do Bloco D no controle de 2010 ou no lote completo."""

import argparse
import csv
import hashlib
import json
import os
from contextlib import closing
from itertools import product
from pathlib import Path
from runpy import run_path
from shutil import copy2, copyfileobj
from tempfile import TemporaryDirectory
from time import perf_counter

import boto3
import duckdb
from botocore.exceptions import BotoCoreError, ClientError

from lote_manifesto import (
    conferir_manifesto_historico, criar_manifesto, gravar_evidencia, sha256_arquivo,
)


SCRIPTS = Path(__file__).resolve().parent
RAIZ = SCRIPTS.parent
EXECUCAO = "execucao_20261129T015024379697Z"
SHA256 = "0c6c48e88a1c34b6e2402d3f93af5f7a006d9e45c22a32747e3baaaa650d2899"
PRODUTOS = ("1005", "1201", "5201")
FLUXOS = (
    ("exportacao", "exportacoes", "EXP"),
    ("importacao", "importacoes", "IMP"),
)
ETAPAS = ("entrada", "sh4", "pais", "municipio")


def carregar_referencia(con, anos):
    caminho = RAIZ / "data" / "validacao_bloco_c" / EXECUCAO / "resumo_sh4.jsonl"
    conteudo = caminho.read_bytes()
    hash_atual = hashlib.sha256(conteudo).hexdigest()
    print(f"Referência: {EXECUCAO} | SHA-256: {hash_atual}")
    if hash_atual != SHA256:
        raise ValueError("O SHA-256 da referência original mudou.")
    linhas = [json.loads(linha) for linha in conteudo.splitlines() if linha.strip()]
    grade = set(product(range(2010, 2027), (fluxo for fluxo, _, _ in FLUXOS), PRODUTOS))
    chaves = [(r["ano"], r["fluxo"], r["SH4"]) for r in linhas]
    if len(chaves) != len(grade) or set(chaves) != grade:
        raise ValueError("A referência não contém os 102 grupos únicos esperados.")
    for r in linhas:
        if (r["ausente"] is not False or r["registros"] <= 0
                or any(r[c] != 0 for c in
                       ("linhas_com_chave_vazia", "kg_invalidos", "fob_invalidos"))
                or any(type(r[c]) is not int for c in ("registros", "kg_liquido", "vl_fob"))):
            raise ValueError(f"Grupo inválido na referência: {r['ano']}, {r['fluxo']}, {r['SH4']}")

    con.execute("""
        CREATE TEMP TABLE resumo_c (
            ano INTEGER, fluxo VARCHAR, SH4 VARCHAR, registros BIGINT,
            kg_liquido HUGEINT, vl_fob HUGEINT, ausente BOOLEAN
        )
    """)
    con.executemany("INSERT INTO resumo_c VALUES (?, ?, ?, ?, ?, ?, ?)", [
        (r["ano"], r["fluxo"], r["SH4"], r["registros"], r["kg_liquido"], r["vl_fob"], r["ausente"])
        for r in linhas if r["ano"] in anos
    ])
    con.execute("CREATE TEMP TABLE anos_esperados (ano INTEGER)")
    con.executemany("INSERT INTO anos_esperados VALUES (?)", [(ano,) for ano in anos])
    con.execute("CREATE TEMP TABLE etapas_esperadas (etapa VARCHAR)")
    con.executemany("INSERT INTO etapas_esperadas VALUES (?)", [(etapa,) for etapa in ETAPAS])
    con.execute("""
        CREATE TEMP TABLE agregados_d (
            etapa VARCHAR, ano INTEGER, fluxo VARCHAR, SH4 VARCHAR, registros BIGINT,
            kg_liquido HUGEINT, vl_fob HUGEINT, metricas_nulas BIGINT
        )
    """)
    con.execute((SCRIPTS / "03_reconcile.sql").read_text(encoding="utf-8-sig"))
    conferir_excecoes(con, "SELECT * FROM qa_c_erros_etapas", "Erros de estágios")
    conferir_excecoes(con, "SELECT * FROM qa_c_erros_referencia", "Erros da referência")
    return hash_atual


def conferir_excecoes(con, consulta, rotulo, parametros=None):
    linhas = con.execute(consulta, parametros).fetchall()
    print(f"{rotulo}: {len(linhas)}")
    if linhas:
        raise ValueError(f"{rotulo}: {linhas[:10]}")


def preparar_entrada(con, arquivo, ano, fluxo, cabecalho):
    with arquivo.open(encoding="latin-1", newline="") as origem:
        if next(csv.reader(origem, delimiter=";", strict=True), None) != cabecalho:
            raise ValueError(f"{arquivo.name}: cabeçalho inesperado")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE entrada AS
        SELECT ROW_NUMBER() OVER () AS id_diagnostico,
               CAST(CO_ANO AS INTEGER) AS ano, TRY_CAST(CO_MES AS INTEGER) AS mes,
               ?::VARCHAR AS fluxo,
               SH4, CO_PAIS, CO_MUN, SG_UF_MUN,
               CASE WHEN regexp_full_match(TRIM(KG_LIQUIDO), '-?[0-9]+')
                    THEN CAST(KG_LIQUIDO AS BIGINT) END AS kg_liquido,
               CASE WHEN regexp_full_match(TRIM(VL_FOB), '-?[0-9]+')
                    THEN CAST(VL_FOB AS BIGINT) END AS vl_fob
        FROM read_csv(?, delim=';', header=true, encoding='latin-1',
                      all_varchar=true, strict_mode=true, ignore_errors=false)
        WHERE SH4 IN (SELECT unnest(?))
    """, [fluxo, str(arquivo), list(PRODUTOS)])
    conferir_excecoes(con, """
        SELECT id_diagnostico FROM entrada
        WHERE ano IS DISTINCT FROM ?
           OR mes IS NULL OR mes NOT BETWEEN 1 AND 12
    """, "Ano ou mês inválido no recorte", [ano])


def emitir_agregados(con, etapa):
    linhas = con.execute(f"""
        INSERT INTO agregados_d
        SELECT ?, ano, fluxo, SH4, COUNT(*), SUM(kg_liquido), SUM(vl_fob),
               COUNT(*) FILTER (WHERE kg_liquido IS NULL OR vl_fob IS NULL)
        FROM {etapa} GROUP BY ano, fluxo, SH4
        RETURNING *
    """, [etapa]).fetchall()
    for linha in sorted(linhas):
        print("Agregado (etapa, ano, fluxo, SH4, registros, kg, FOB, medidas nulas):", linha)


def juntar(con, fluxo):
    emitir_agregados(con, "entrada")
    anterior = "entrada"
    for etapa, dimensao, chave_fato, chave_dim in (
        ("sh4", "dim_ncm", "SH4", "CO_SH4"),
        ("pais", "dim_paises", "CO_PAIS", "CO_PAIS"),
        ("municipio", "dim_municipios", "CO_MUN", "CO_MUN_GEO"),
    ):
        uf = ", d.SG_UF AS uf_mestre" if etapa == "municipio" else ""
        con.execute(f"""
            CREATE OR REPLACE TEMP TABLE {etapa} AS
            SELECT f.*, d.{chave_dim} AS chave_{etapa}{uf}
            FROM {anterior} AS f
            LEFT JOIN {dimensao} AS d ON f.{chave_fato} = d.{chave_dim}
        """)
        resultado = con.execute(f"""
            WITH por_linha AS (
                SELECT id_diagnostico, COUNT(chave_{etapa}) AS correspondencias
                FROM {etapa} GROUP BY id_diagnostico
            )
            SELECT COUNT(*) FILTER (WHERE COALESCE(correspondencias, 0) = 0),
                   COUNT(*) FILTER (WHERE correspondencias = 1),
                   COUNT(*) FILTER (WHERE correspondencias > 1)
            FROM entrada LEFT JOIN por_linha USING (id_diagnostico)
        """).fetchone()
        zero, uma, varias = resultado
        print(f"Cardinalidade {fluxo}/{etapa}: zero={zero}, uma={uma}, múltiplas={varias}")
        emitir_agregados(con, etapa)
        if zero or varias or not uma:
            raise ValueError(f"Cardinalidade reprovada em {fluxo}/{etapa}")
        anterior = etapa


def verificar_uf_e_grao(con):
    faltantes, divergentes = con.execute("""
        SELECT COUNT(*) FILTER (WHERE uf_fato IS NULL OR uf_mestre IS NULL),
               COUNT(*) FILTER (WHERE uf_fato <> uf_mestre)
        FROM (
            SELECT NULLIF(TRIM(SG_UF_MUN), '') AS uf_fato,
                   NULLIF(TRIM(uf_mestre), '') AS uf_mestre
            FROM municipio WHERE chave_municipio IS NOT NULL
        )
    """).fetchone()
    print(f"UF: ausentes={faltantes}, divergentes={divergentes}")
    if faltantes or divergentes:
        print("Amostra de exceções de UF:", con.execute("""
            SELECT id_diagnostico, CO_MUN, SG_UF_MUN, uf_mestre
            FROM municipio WHERE chave_municipio IS NOT NULL
              AND (NULLIF(TRIM(SG_UF_MUN), '') IS NULL
                OR NULLIF(TRIM(uf_mestre), '') IS NULL
                OR TRIM(SG_UF_MUN) <> TRIM(uf_mestre))
            ORDER BY id_diagnostico LIMIT 10
        """).fetchall())

    colisoes = {}
    for rotulo, uf in (("com_uf", ", SG_UF_MUN"), ("sem_uf", "")):
        chave = f"ano, mes, SH4, CO_PAIS, CO_MUN{uf}"
        grupos = con.execute(f"""
            SELECT {chave}, COUNT(*) AS linhas, MIN(id_diagnostico) AS primeiro_id,
                   COUNT(DISTINCT (kg_liquido, vl_fob)) AS pares_de_medidas
            FROM entrada GROUP BY {chave} HAVING COUNT(*) > 1
            ORDER BY {chave}
        """).fetchall()
        colisoes[rotulo] = len(grupos)
        print(f"Colisões {rotulo}: {len(grupos)}")
        if grupos:
            print(f"Amostra {rotulo} (chave, linhas, primeiro ID, pares de medidas):", grupos[:10])
    return faltantes, divergentes, colisoes["com_uf"], colisoes["sem_uf"]


def conferir_reconciliacao(con, etapas, grupos_por_etapa):
    conferir_excecoes(con, "SELECT * FROM qa_c_erros_etapas", "Erros de estágios")
    conferir_excecoes(con, "SELECT * FROM qa_c_erros_referencia", "Erros da referência")
    conferir_excecoes(con, "SELECT * FROM qa_c_comparacao WHERE resultado <> 'ok'",
                       "Exceções da comparação")
    aprovados = dict(con.execute("""
        SELECT etapa, COUNT(*) FROM qa_c_comparacao WHERE resultado = 'ok' GROUP BY etapa
    """).fetchall())
    if aprovados != dict.fromkeys(etapas, grupos_por_etapa):
        raise ValueError(f"Quantidade de grupos aprovados inesperada: {aprovados}")
    print("Grupos aprovados:", {etapa: aprovados[etapa] for etapa in etapas})
    return sum(aprovados.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="Testa com cópias de data/raw.")
    parser.add_argument("--lote-completo", action="store_true", help="Valida os 34 arquivos de 2010 a 2026.")
    postgres = parser.add_mutually_exclusive_group()
    postgres.add_argument("--carregar-postgres", action="store_true", help="Publica a primeira carga em natter_etl.")
    postgres.add_argument("--conferir-postgres", action="store_true", help="Confere a carga publicada, somente leitura.")
    parser.add_argument(
        "--manifesto-historico", type=Path,
        help="Manifesto confiável preservado da publicação original; use apenas com --conferir-postgres.",
    )
    parser.add_argument(
        "--saida-evidencia", type=Path,
        help="Caminho local aprovado para novo JSON de evidência; use apenas com --conferir-postgres.",
    )
    args = parser.parse_args()
    preparar_postgres = args.carregar_postgres or args.conferir_postgres
    if preparar_postgres and (args.local or not args.lote_completo):
        parser.error("Os modos PostgreSQL exigem --lote-completo com origem S3.")
    if not args.conferir_postgres and (args.manifesto_historico or args.saida_evidencia):
        parser.error("--manifesto-historico e --saida-evidencia exigem --conferir-postgres.")
    if args.saida_evidencia and (
        args.saida_evidencia.exists() or not args.saida_evidencia.parent.is_dir()
    ):
        parser.error("--saida-evidencia exige um arquivo novo em um diretório existente.")
    anos = range(2010, 2027) if args.lote_completo else (2010,)
    arquivos = [
        (ano, fluxo, f"{pasta}/{sigla}_{ano}_MUN.csv")
        for ano in anos for fluxo, pasta, sigla in FLUXOS
    ]
    if not args.local:
        bucket = os.getenv("NATTER_S3_BUCKET", "").strip()
        prefixo = os.getenv("NATTER_S3_PREFIX", "").strip().strip("/")
        regiao = os.getenv("NATTER_AWS_REGION", "").strip()
        if not all((bucket, prefixo, regiao)):
            raise SystemExit("Configure NATTER_S3_BUCKET, NATTER_S3_PREFIX e NATTER_AWS_REGION na sessão.")
        s3 = boto3.client("s3", region_name=regiao)

    hashes_objetos = {}

    def obter(relativo, destino):
        if args.local:
            copy2(RAIZ / "data" / "raw" / destino.name, destino)
            print(f"LOCAL {relativo} | bytes: {destino.stat().st_size}")
            return
        try:
            objeto = s3.get_object(Bucket=bucket, Key=f"{prefixo}/{relativo}")
            with closing(objeto["Body"]) as corpo, destino.open("wb") as saida:
                copyfileobj(corpo, saida)
        except ClientError as erro:
            raise ValueError(f"{relativo}: S3 {erro.response['Error']['Code']}") from None
        except BotoCoreError as erro:
            raise ValueError(f"{relativo}: {type(erro).__name__}") from None
        tamanho = destino.stat().st_size
        if tamanho == 0 or tamanho != objeto["ContentLength"]:
            raise ValueError(f"{relativo}: tamanho recebido divergente")
        if args.conferir_postgres:
            hashes_objetos[relativo] = sha256_arquivo(destino)
        print(f"S3 {relativo} | bytes recebidos/esperados: {tamanho}/{objeto['ContentLength']}")

    extracao = run_path(str(SCRIPTS / "01_extract.py"))
    dimensoes = run_path(str(SCRIPTS / "03_validate_dimensions.py"))
    inicio = perf_counter()
    with TemporaryDirectory() as temporario, duckdb.connect() as con:
        referencia_sha256 = carregar_referencia(con, anos)
        for nome, *config in dimensoes["MESTRES"]:
            caminho = Path(temporario) / nome
            obter(f"dados_mestres/{nome}", caminho)
            dimensoes["preparar"](con, caminho, extracao["CABECALHOS_MESTRES"][nome], *config)
        falhas = []
        diagnosticos = []
        arquivos_tratados = []
        for indice, (ano, fluxo, relativo) in enumerate(arquivos, 1):
            inicio_arquivo = perf_counter()
            caminho = Path(temporario) / Path(relativo).name
            print(f"[{indice}/{len(arquivos)}] {relativo}", flush=True)
            try:
                obter(relativo, caminho)
                preparar_entrada(con, caminho, ano, fluxo, extracao["CABECALHO_MUNICIPAL"])
                juntar(con, fluxo)
                diagnostico = verificar_uf_e_grao(con)
                if preparar_postgres and not any(diagnostico):
                    parquet = caminho.with_suffix(".parquet")
                    con.execute("""
                        COPY (
                            SELECT ano, mes, SH4 AS sh4, CO_PAIS AS co_pais,
                                   CO_MUN AS co_mun, kg_liquido, vl_fob
                            FROM municipio
                        ) TO ? (FORMAT PARQUET)
                    """, [str(parquet)])
                    arquivos_tratados.append((fluxo, parquet))
                diagnosticos.append(diagnostico)
            except (OSError, ValueError, duckdb.Error) as erro:
                falhas.append(relativo)
                print(f"Falha em {relativo}: {erro}", flush=True)
            finally:
                for tabela in reversed(ETAPAS):
                    con.execute(f"DROP TABLE IF EXISTS {tabela}")
                caminho.unlink(missing_ok=True)
                print(f"Tempo de {relativo}: {perf_counter() - inicio_arquivo:.2f} s", flush=True)
        totais = [sum(linha[i] for linha in diagnosticos) for i in range(4)]
        print(f"Arquivos concluídos: {len(diagnosticos)}/{len(arquivos)} | Falhas: {falhas}")
        print(f"UF ausentes: {totais[0]} | UF divergentes: {totais[1]} | "
              f"Colisões com UF: {totais[2]} | Colisões sem UF: {totais[3]}")
        print(f"Tempo total: {perf_counter() - inicio:.2f} s", flush=True)
        grupos_por_etapa = len(arquivos) * len(PRODUTOS)
        aprovados = conferir_reconciliacao(con, ETAPAS, grupos_por_etapa)
        if falhas or any(totais):
            raise SystemExit("Validação pendente: revise as falhas e exceções de UF ou de grão.")
        escopo = "Lote 2010–2026" if args.lote_completo else "Controle 2010"
        origem = "LOCAL" if args.local else "S3"
        print(f"{escopo} {origem} aprovado: {aprovados} comparações.")

        if not preparar_postgres:
            return

        from postgres_load import conferir_postgres, primeira_carga

        etapas = (*ETAPAS, "postgresql")
        con.execute("INSERT INTO etapas_esperadas VALUES ('postgresql')")

        def validar_postgres():
            return conferir_reconciliacao(con, etapas, grupos_por_etapa)

        if args.carregar_postgres:
            comparacoes = primeira_carga(con, arquivos_tratados, validar_postgres)
            print(f"Primeira carga confirmada no PostgreSQL: {comparacoes} comparações.")
            return

        esperados = {relativo for _, _, relativo in arquivos}
        esperados.update(f"dados_mestres/{nome}" for nome, *_ in dimensoes["MESTRES"])
        manifesto = criar_manifesto(
            SCRIPTS, hashes_objetos, esperados, referencia_sha256, duckdb.__version__,
        )
        if args.manifesto_historico:
            conferir_manifesto_historico(args.manifesto_historico, manifesto)

        comparacoes, diferencas = conferir_postgres(con, arquivos_tratados, validar_postgres)
        resultado = "lote já aplicado" if args.manifesto_historico else "equivalência dos dados preparados"
        if args.saida_evidencia:
            gravar_evidencia(args.saida_evidencia, {
                "resultado": resultado,
                "manifesto": manifesto,
                "comparacoes_integradas": comparacoes,
                "grupos_postgresql": grupos_por_etapa,
                "comparacao_exata": diferencas,
            })
            print(f"Evidência local: {args.saida_evidencia}")
        print(f"{resultado}: {grupos_por_etapa} grupos PostgreSQL, {comparacoes} comparações integradas.")


if __name__ == "__main__":
    main()
