"""Consulta os fatos de comércio exterior no PostgreSQL local."""

import os

import pandas as pd
import streamlit as st
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError


FLUXOS = {"Ambos": None, "Exportações": "Exportação", "Importações": "Importação"}
METRICAS = {"Valor FOB (US$)": "vl_fob", "Peso líquido (kg)": "kg_liquido"}
LIMITE_DETALHE = 200

FATOS_FILTRADOS = """
WITH fatos AS (
    SELECT 'Exportação' AS fluxo, ano, mes, sh4, co_pais, co_mun, kg_liquido, vl_fob
    FROM public.fato_exportacoes
    WHERE :fluxo IN ('Ambos', 'Exportação')
      AND ano BETWEEN :ano_inicial AND :ano_final
      AND mes BETWEEN :mes_inicial AND :mes_final
      AND (:sh4 = '' OR sh4 = :sh4)
      AND (:pais = '' OR co_pais = :pais)
      AND (:municipio = '' OR co_mun = :municipio)
    UNION ALL
    SELECT 'Importação', ano, mes, sh4, co_pais, co_mun, kg_liquido, vl_fob
    FROM public.fato_importacoes
    WHERE :fluxo IN ('Ambos', 'Importação')
      AND ano BETWEEN :ano_inicial AND :ano_final
      AND mes BETWEEN :mes_inicial AND :mes_final
      AND (:sh4 = '' OR sh4 = :sh4)
      AND (:pais = '' OR co_pais = :pais)
      AND (:municipio = '' OR co_mun = :municipio)
)
"""

SERIE = text(FATOS_FILTRADOS + """
SELECT ano, mes, fluxo, COUNT(*) AS registros,
       SUM(kg_liquido) AS kg_liquido, SUM(vl_fob) AS vl_fob
FROM fatos
GROUP BY ano, mes, fluxo
ORDER BY ano, mes, fluxo
""")

DETALHE = text(FATOS_FILTRADOS + """
SELECT f.ano, f.mes, f.fluxo, f.sh4, s.descricao AS produto,
       f.co_pais, p.nome_pais AS pais, f.co_mun,
       m.nome_municipio AS municipio, m.sg_uf AS uf, f.kg_liquido, f.vl_fob
FROM fatos AS f
JOIN public.dim_ncm AS s ON s.co_sh4 = f.sh4
JOIN public.dim_paises AS p ON p.co_pais = f.co_pais
JOIN public.dim_municipios AS m ON m.co_mun_geo = f.co_mun
ORDER BY f.ano DESC, f.mes DESC, f.fluxo, f.sh4, f.co_pais, f.co_mun
LIMIT :limite
""")


@st.cache_resource
def conectar():
    url = URL.create(
        "postgresql+psycopg",
        host="127.0.0.1",
        port=int(os.getenv("PGPORT") or "5432"),
        database="natter_etl",
    )
    return create_engine(
        url, connect_args={"connect_timeout": 5}, hide_parameters=True,
        pool_pre_ping=True, isolation_level="REPEATABLE READ",
    ).execution_options(postgresql_readonly=True)


@st.cache_data(ttl=300, show_spinner=False)
def carregar_opcoes():
    with conectar().begin() as conexao:
        anos = conexao.execute(text("""
            SELECT MIN(ano), MAX(ano) FROM (
                SELECT MIN(ano) AS ano FROM public.fato_exportacoes
                UNION ALL SELECT MAX(ano) FROM public.fato_exportacoes
                UNION ALL SELECT MIN(ano) FROM public.fato_importacoes
                UNION ALL SELECT MAX(ano) FROM public.fato_importacoes
            ) AS limites
        """)).one()
        produtos = conexao.execute(text("""
            SELECT co_sh4, descricao FROM public.dim_ncm AS d
            WHERE EXISTS (SELECT 1 FROM public.fato_exportacoes AS f WHERE f.sh4 = d.co_sh4)
               OR EXISTS (SELECT 1 FROM public.fato_importacoes AS f WHERE f.sh4 = d.co_sh4)
            ORDER BY co_sh4
        """)).all()
        paises = conexao.execute(text("""
            SELECT co_pais, nome_pais FROM public.dim_paises ORDER BY nome_pais, co_pais
        """)).all()
        municipios = conexao.execute(text("""
            SELECT co_mun_geo, nome_municipio, sg_uf FROM public.dim_municipios
            ORDER BY nome_municipio, sg_uf, co_mun_geo
        """)).all()
    return (
        tuple(anos),
        {codigo: f"{codigo} — {nome}" for codigo, nome in produtos},
        {codigo: f"{nome} ({codigo})" for codigo, nome in paises},
        {codigo: f"{nome}/{uf} ({codigo})" for codigo, nome, uf in municipios},
    )


def consultar(parametros):
    with conectar().begin() as conexao:
        serie = conexao.execute(SERIE, parametros).mappings().all()
        detalhe = conexao.execute(
            DETALHE, {**parametros, "limite": LIMITE_DETALHE}
        ).mappings().all() if serie else []
    return serie, detalhe


def selecionar(rotulo, opcoes):
    return st.selectbox(
        rotulo, ["", *opcoes],
        format_func=lambda codigo: opcoes[codigo] if codigo else "Todos",
    )


def numero(valor):
    return f"{valor:,}".replace(",", ".")


def main():
    st.set_page_config(page_title="Comércio exterior | Natter ETL", layout="wide")
    st.title("Comércio exterior")
    st.caption("Dados municipais do Comex Stat. Em 2026, a cobertura vai de janeiro a outubro nos dois fluxos.")

    try:
        (primeiro_ano, ultimo_ano), produtos, paises, municipios = carregar_opcoes()
    except (SQLAlchemyError, ValueError):
        st.error("Não foi possível consultar o PostgreSQL local. Confira a conexão e a carga do banco natter_etl.")
        return

    if primeiro_ano is None:
        st.info("As tabelas de comércio exterior estão vazias.")
        return

    anos = range(primeiro_ano, ultimo_ano + 1)
    with st.form("filtros"):
        primeira, segunda, terceira = st.columns(3)
        with primeira:
            fluxo = st.selectbox("Fluxo", list(FLUXOS))
            produto = selecionar("Produto SH4", produtos)
        with segunda:
            ano_inicial = st.selectbox("Ano inicial", anos, index=len(anos) - 1)
            ano_final = st.selectbox("Ano final", anos, index=len(anos) - 1)
            mes_inicial, mes_final = st.slider("Meses de cada ano", 1, 12, (1, 12))
        with terceira:
            pais = selecionar("País de origem ou destino", paises)
            municipio = selecionar("Município", municipios)
            metrica = st.selectbox("Métrica do gráfico", list(METRICAS))
        consultar_filtros = st.form_submit_button("Consultar", type="primary")

    if not consultar_filtros:
        return
    if ano_inicial > ano_final:
        st.warning("O ano inicial deve ser anterior ou igual ao ano final.")
        return
    if ano_inicial < 2026 <= ano_final and mes_final > 10:
        st.info("Para comparar com 2026 usando meses equivalentes, selecione meses até outubro.")

    parametros = {
        "fluxo": FLUXOS[fluxo] or "Ambos",
        "ano_inicial": ano_inicial, "ano_final": ano_final,
        "mes_inicial": mes_inicial, "mes_final": mes_final,
        "sh4": produto, "pais": pais, "municipio": municipio,
    }
    try:
        with st.spinner("Consultando o PostgreSQL…"):
            serie, detalhe = consultar(parametros)
    except SQLAlchemyError:
        st.error("A consulta falhou. Confira a disponibilidade do PostgreSQL e tente novamente.")
        return
    if not serie:
        st.info("Nenhuma movimentação encontrada com esses filtros.")
        return

    fob, peso = st.columns(2)
    fob.metric("Valor FOB (US$)", numero(sum(int(linha["vl_fob"]) for linha in serie)))
    peso.metric("Peso líquido (kg)", numero(sum(int(linha["kg_liquido"]) for linha in serie)))

    st.subheader("Evolução mensal")
    tabela = pd.DataFrame(serie)
    tabela["Período"] = pd.to_datetime(
        {"year": tabela["ano"], "month": tabela["mes"], "day": 1}
    )
    coluna = METRICAS[metrica]
    tabela[metrica] = tabela[coluna].map(int)
    st.line_chart(tabela, x="Período", y=metrica, color="fluxo")

    st.subheader("Detalhe das movimentações")
    total = sum(linha["registros"] for linha in serie)
    st.caption(f"{numero(len(detalhe))} de {numero(total)} registros, em ordem de período mais recente.")
    st.dataframe(pd.DataFrame(detalhe), hide_index=True)


if __name__ == "__main__":
    main()
