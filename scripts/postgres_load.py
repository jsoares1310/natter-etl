"""Publica ou confere a carga validada no banco dedicado natter_etl."""

import os

from sqlalchemy import (
    BigInteger, CheckConstraint, Column, ForeignKey, Integer, MetaData,
    SmallInteger, String, Table, create_engine, func, inspect, literal_column, select,
)
from sqlalchemy.engine import URL


BANCO = "natter_etl"
METADADOS = MetaData(schema="public")
DIM_NCM = Table(
    "dim_ncm", METADADOS,
    Column("co_sh4", String(4), primary_key=True),
    Column("descricao", String, nullable=False),
)
DIM_PAISES = Table(
    "dim_paises", METADADOS,
    Column("co_pais", String(3), primary_key=True),
    Column("nome_pais", String, nullable=False),
)
DIM_MUNICIPIOS = Table(
    "dim_municipios", METADADOS,
    Column("co_mun_geo", String(7), primary_key=True),
    Column("nome_municipio", String, nullable=False),
    Column("sg_uf", String(2), nullable=False),
)
DIMENSOES = (
    (DIM_NCM, "SELECT CO_SH4, NO_SH4_POR FROM dim_ncm"),
    (DIM_PAISES, "SELECT CO_PAIS, NO_PAIS FROM dim_paises"),
    (DIM_MUNICIPIOS, "SELECT CO_MUN_GEO, NO_MUN_MIN, SG_UF FROM dim_municipios"),
)


def tabela_fato(nome):
    return Table(
        nome, METADADOS,
        Column("ano", Integer, primary_key=True),
        Column("mes", SmallInteger, primary_key=True),
        Column("sh4", String(4), ForeignKey(DIM_NCM.c.co_sh4), primary_key=True),
        Column("co_pais", String(3), ForeignKey(DIM_PAISES.c.co_pais), primary_key=True),
        Column("co_mun", String(7), ForeignKey(DIM_MUNICIPIOS.c.co_mun_geo), primary_key=True),
        Column("kg_liquido", BigInteger, nullable=False),
        Column("vl_fob", BigInteger, nullable=False),
        CheckConstraint("mes BETWEEN 1 AND 12", name=f"ck_{nome}_mes"),
    )


FATOS = {
    "exportacao": tabela_fato("fato_exportacoes"),
    "importacao": tabela_fato("fato_importacoes"),
}


def inserir_lotes(destino, tabela, origem):
    colunas = tuple(tabela.c.keys())
    while linhas := origem.fetchmany(1000):
        destino.execute(tabela.insert(), [
            dict(zip(colunas, linha, strict=True)) for linha in linhas
        ])


def agregar_destino(destino, duck):
    for fluxo, fato in FATOS.items():
        consulta = select(
            fato.c.ano, fato.c.sh4, func.count(),
            func.sum(fato.c.kg_liquido), func.sum(fato.c.vl_fob),
            func.count().filter(fato.c.kg_liquido.is_(None) | fato.c.vl_fob.is_(None)),
        ).group_by(fato.c.ano, fato.c.sh4)
        grupos = [
            ("postgresql", ano, fluxo, sh4, registros,
             int(kg) if kg is not None else None,
             int(fob) if fob is not None else None, nulas)
            for ano, sh4, registros, kg, fob, nulas in destino.execute(consulta)
        ]
        if grupos:
            duck.executemany("INSERT INTO agregados_d VALUES (?, ?, ?, ?, ?, ?, ?, ?)", grupos)


def criar_engine():
    url = URL.create(
        "postgresql+psycopg", host="127.0.0.1",
        port=int(os.getenv("PGPORT") or "5432"), database=BANCO,
    )
    return create_engine(url, hide_parameters=True)


def primeira_carga(duck, arquivos_tratados, validar):
    engine = criar_engine()
    try:
        with engine.begin() as destino:
            if destino.scalar(select(func.current_database())) != BANCO:
                raise ValueError("O destino deve ser o banco dedicado natter_etl.")
            inspetor = inspect(destino)
            existentes = [
                tabela.name for tabela in METADADOS.sorted_tables
                if inspetor.has_table(tabela.name, schema="public")
            ]
            if existentes:
                raise ValueError(f"Primeira carga recusada. Objetos já existentes: {existentes}")
            METADADOS.create_all(destino, checkfirst=False)
            for tabela, consulta in DIMENSOES:
                inserir_lotes(destino, tabela, duck.execute(consulta))
                esperado = duck.execute(f"SELECT COUNT(*) FROM {tabela.name}").fetchone()[0]
                gravadas = destino.scalar(select(func.count()).select_from(tabela))
                if gravadas != esperado:
                    raise ValueError(f"Contagem divergente em {tabela.name}: {gravadas}/{esperado}")
            for fluxo, arquivo in arquivos_tratados:
                inserir_lotes(destino, FATOS[fluxo], duck.execute(
                    """SELECT ano, mes, sh4, co_pais, co_mun, kg_liquido, vl_fob
                       FROM read_parquet(?)""", [str(arquivo)]
                ))
                print(f"Inserção na transação: {arquivo.stem}", flush=True)
            agregar_destino(destino, duck)
            comparacoes = validar()
        return comparacoes
    finally:
        engine.dispose()



def comparar_tabela(destino, duck, tabela, consulta, parametros=()):
    colunas = tuple(tabela.c.keys())
    tipos = tuple(coluna.type.python_type for coluna in tabela.c)
    duck.execute(
        f"CREATE OR REPLACE TEMP TABLE conferencia_preparada AS {consulta}", parametros,
    )
    duck.execute("""
        CREATE OR REPLACE TEMP TABLE conferencia_postgres AS
        SELECT * FROM conferencia_preparada LIMIT 0
    """)
    marcadores = ", ".join("?" for _ in colunas)
    instrucao = select(literal_column("*")).select_from(tabela).execution_options(yield_per=1000)
    with destino.execute(instrucao) as resultado:
        if set(resultado.keys()) != set(colunas):
            raise ValueError(f"Colunas inesperadas em {tabela.name}.")
        for bloco in resultado.mappings().partitions():
            linhas = [tuple(linha[coluna] for coluna in colunas) for linha in bloco]
            if any(
                valor is not None and type(valor) is not tipo
                for linha in linhas for valor, tipo in zip(linha, tipos, strict=True)
            ):
                raise ValueError(f"Tipos inesperados em {tabela.name}.")
            duck.executemany(
                f"INSERT INTO conferencia_postgres VALUES ({marcadores})", linhas,
            )

    ausentes, extras = duck.execute("""
        WITH ausentes AS (
            SELECT * FROM conferencia_preparada
            EXCEPT ALL
            SELECT * FROM conferencia_postgres
        ), extras AS (
            SELECT * FROM conferencia_postgres
            EXCEPT ALL
            SELECT * FROM conferencia_preparada
        )
        SELECT (SELECT COUNT(*) FROM ausentes), (SELECT COUNT(*) FROM extras)
    """).fetchone()
    duck.execute("DROP TABLE conferencia_postgres")
    duck.execute("DROP TABLE conferencia_preparada")
    return {"ausentes": ausentes, "extras": extras}


def conferir_postgres(duck, arquivos_tratados, validar):
    engine = criar_engine()
    try:
        with engine.connect() as destino, destino.begin():
            destino.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            estado = destino.execute(select(
                func.current_database(),
                func.current_setting("transaction_isolation"),
                func.current_setting("transaction_read_only"),
            )).one()
            if tuple(estado) != (BANCO, "repeatable read", "on"):
                raise ValueError("A conferência exige natter_etl em REPEATABLE READ READ ONLY.")
            print("Sessão PostgreSQL: transaction_read_only=on, repeatable read.", flush=True)

            comparacao = {
                tabela.name: comparar_tabela(destino, duck, tabela, consulta)
                for tabela, consulta in DIMENSOES
            }
            for fluxo, tabela in FATOS.items():
                caminhos = [str(arquivo) for tipo, arquivo in arquivos_tratados if tipo == fluxo]
                consulta = "SELECT ano, mes, sh4, co_pais, co_mun, kg_liquido, vl_fob FROM read_parquet(?)"
                comparacao[tabela.name] = comparar_tabela(destino, duck, tabela, consulta, [caminhos])

            for tabela, diferencas in comparacao.items():
                print(f"Conferência exata {tabela}: {diferencas}", flush=True)
            if any(d["ausentes"] or d["extras"] for d in comparacao.values()):
                raise ValueError("As cinco tabelas não coincidem com os dados preparados.")

            agregar_destino(destino, duck)
            return validar(), comparacao
    finally:
        engine.dispose()
