"""Consulta os fatos de comércio exterior no PostgreSQL local."""

import os

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError


FLUXOS = {"Ambos": None, "Exportações": "Exportação", "Importações": "Importação"}
METRICAS = {"Valor FOB (US$)": "vl_fob", "Peso líquido (kg)": "kg_liquido"}
TITULOS_PAISES = {"Exportação": "Países de destino", "Importação": "Países de origem"}
MESES = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")
LIMITE_DETALHE = 200
LIMITE_RANKING = 10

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

RANKINGS = text(FATOS_FILTRADOS + """
, totais AS (
    SELECT fluxo,
           CASE WHEN GROUPING(co_pais) = 0 THEN 'pais' ELSE 'municipio' END AS tipo,
           COALESCE(co_pais, co_mun) AS codigo,
           SUM(CASE WHEN :metrica = 'vl_fob' THEN vl_fob ELSE kg_liquido END) AS valor
    FROM fatos
    GROUP BY GROUPING SETS ((fluxo, co_pais), (fluxo, co_mun))
), ordenados AS (
    SELECT fluxo, tipo, codigo, valor,
           ROW_NUMBER() OVER (PARTITION BY fluxo, tipo ORDER BY valor DESC, codigo) AS posicao
    FROM totais
)
SELECT fluxo, tipo, codigo, valor
FROM ordenados
WHERE posicao <= :limite
ORDER BY fluxo, tipo, posicao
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


def consultar(parametros, metrica):
    with conectar().begin() as conexao:
        serie = conexao.execute(SERIE, parametros).mappings().all()
        if not serie:
            return [], [], []
        rankings = conexao.execute(
            RANKINGS, {**parametros, "metrica": metrica, "limite": LIMITE_RANKING}
        ).mappings().all()
        detalhe = conexao.execute(
            DETALHE, {**parametros, "limite": LIMITE_DETALHE}
        ).mappings().all()
    return serie, rankings, detalhe


def selecionar(rotulo, opcoes, padrao=""):
    codigos = ["", *opcoes]
    return st.selectbox(
        rotulo, codigos, index=codigos.index(padrao) if padrao in codigos else 0,
        format_func=lambda codigo: opcoes[codigo] if codigo else "Todos",
    )


def numero(valor):
    return f"{valor:,}".replace(",", ".")


def grafico_evolucao(serie, granularidade, metrica):
    tabela = pd.DataFrame(serie)
    tabela["valor"] = tabela[METRICAS[metrica]].map(int)
    if granularidade == "Anual":
        tabela = tabela.groupby(["ano", "fluxo"], as_index=False)["valor"].sum()
        periodo = alt.X("ano:O", title="Ano")
        dica_periodo = alt.Tooltip("ano:O", title="Ano")
    else:
        tabela["periodo"] = pd.to_datetime(
            {"year": tabela["ano"], "month": tabela["mes"], "day": 1}
        )
        periodo = alt.X("periodo:T", title="Mês", axis=alt.Axis(format="%m/%Y"))
        dica_periodo = alt.Tooltip("periodo:T", title="Mês", format="%m/%Y")

    tabela["valor_formatado"] = tabela["valor"].map(numero)
    return alt.Chart(tabela).mark_line(point=True).encode(
        x=periodo,
        y=alt.Y("valor:Q", title=metrica),
        color=alt.Color("fluxo:N", title="Fluxo"),
        tooltip=[dica_periodo, alt.Tooltip("fluxo:N", title="Fluxo"),
                 alt.Tooltip("valor_formatado:N", title=metrica)],
    )


def grafico_ranking(linhas, opcoes, metrica):
    tabela = pd.DataFrame(linhas)
    tabela["local"] = tabela["codigo"].map(lambda codigo: opcoes.get(codigo, codigo))
    tabela["valor"] = tabela["valor"].map(int)
    tabela["valor_formatado"] = tabela["valor"].map(numero)
    return alt.Chart(tabela).mark_bar().encode(
        x=alt.X("valor:Q", title=metrica),
        y=alt.Y("local:N", title=None, sort=tabela["local"].tolist()),
        tooltip=[alt.Tooltip("local:N", title="Local"),
                 alt.Tooltip("valor_formatado:N", title=metrica)],
    )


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
    ano_padrao_final = 2025 if 2025 in anos else ultimo_ano
    ano_padrao_inicial = max(primeiro_ano, ano_padrao_final - 4)
    with st.form("filtros"):
        primeira, segunda, terceira = st.columns(3)
        with primeira:
            fluxo = st.selectbox("Fluxo", list(FLUXOS), index=1)
            produto = selecionar("Produto SH4", produtos, padrao="1005")
            granularidade = st.radio("Granularidade", ["Anual", "Mensal"], horizontal=True)
        with segunda:
            ano_inicial = st.selectbox("Ano inicial", anos, index=anos.index(ano_padrao_inicial))
            ano_final = st.selectbox("Ano final", anos, index=anos.index(ano_padrao_final))
            mes_inicial, mes_final = st.slider("Meses de cada ano", 1, 12, (1, 12))
        with terceira:
            pais = selecionar("País de origem ou destino", paises)
            municipio = selecionar("Município", municipios)
            metrica = st.selectbox("Métrica do gráfico", list(METRICAS))
        st.form_submit_button("Consultar", type="primary")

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
            serie, rankings, detalhe = consultar(parametros, METRICAS[metrica])
    except SQLAlchemyError:
        st.error("A consulta falhou. Confira a disponibilidade do PostgreSQL e tente novamente.")
        return
    if not serie:
        st.info("Nenhuma movimentação encontrada com esses filtros.")
        return

    fob, peso, registros = st.columns(3)
    fob.metric("Valor FOB (US$)", numero(sum(int(linha["vl_fob"]) for linha in serie)))
    peso.metric("Peso líquido (kg)", numero(sum(int(linha["kg_liquido"]) for linha in serie)))
    total = sum(linha["registros"] for linha in serie)
    registros.metric("Registros", numero(total))

    st.subheader(f"Evolução {granularidade.lower()}")
    mes_de, mes_ate = MESES[mes_inicial - 1], MESES[mes_final - 1]
    meses = mes_de if mes_inicial == mes_final else f"{mes_de} a {mes_ate}"
    st.caption(f"Meses selecionados em cada ano · {meses}")
    st.altair_chart(grafico_evolucao(serie, granularidade, metrica), width="stretch")

    for nome_fluxo, titulo_paises in TITULOS_PAISES.items():
        if parametros["fluxo"] not in ("Ambos", nome_fluxo):
            continue
        st.subheader(f"Rankings de {nome_fluxo.lower()}")
        linhas_fluxo = [linha for linha in rankings if linha["fluxo"] == nome_fluxo]
        if not linhas_fluxo:
            st.info("Nenhuma movimentação neste fluxo com esses filtros.")
            continue
        coluna_pais, coluna_municipio = st.columns(2)
        with coluna_pais:
            st.markdown(f"**Top {LIMITE_RANKING} · {titulo_paises}**")
            linhas = [linha for linha in linhas_fluxo if linha["tipo"] == "pais"]
            st.altair_chart(grafico_ranking(linhas, paises, metrica), width="stretch")
        with coluna_municipio:
            st.markdown(f"**Top {LIMITE_RANKING} · Municípios/UF**")
            linhas = [linha for linha in linhas_fluxo if linha["tipo"] == "municipio"]
            st.altair_chart(grafico_ranking(linhas, municipios, metrica), width="stretch")
            st.caption("Município do domicílio fiscal da empresa.")

    st.subheader("Detalhe das movimentações")
    st.caption(f"{numero(len(detalhe))} de {numero(total)} registros, em ordem de período mais recente.")
    st.dataframe(pd.DataFrame(detalhe), hide_index=True)


if __name__ == "__main__":
    main()
