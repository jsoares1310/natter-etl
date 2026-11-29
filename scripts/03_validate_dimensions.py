"""Prepara e valida os três mestres do S3 em um DuckDB temporário."""

import csv
import json
import os
from contextlib import closing
from pathlib import Path
from runpy import run_path
from shutil import copyfileobj
from tempfile import TemporaryDirectory

import boto3
import duckdb
from botocore.exceptions import BotoCoreError, ClientError


def normalizar_sh(origem, destino):
    with origem.open(encoding="latin-1", newline="") as entrada, destino.open(
        "w", encoding="utf-8", newline=""
    ) as saida:
        escritor = csv.writer(saida, delimiter=";", quoting=csv.QUOTE_ALL)
        for numero, linha in enumerate(entrada, 1):
            linha = linha.rstrip("\r\n")
            if not (linha.startswith('"') and linha.endswith('"')
                    and linha.count('";"') == 15):
                raise ValueError(f"NCM_SH.csv: estrutura inesperada na linha {numero}")
            escritor.writerow(linha[1:-1].split('";"'))


def preparar(con, bruto, cabecalho, tabela, chave, atributos, largura, especiais):
    arquivo = bruto
    encoding = "latin-1"
    if tabela == "dim_ncm":
        arquivo = bruto.with_name("sh_utf8.csv")
        normalizar_sh(bruto, arquivo)
        encoding = "utf-8"

    with arquivo.open(encoding=encoding, newline="") as entrada:
        leitor = csv.reader(entrada, delimiter=";", strict=True)
        if next(leitor, None) != cabecalho:
            raise ValueError(f"{bruto.name}: cabeçalho inesperado")
        originais = 0
        for numero, registro in enumerate(leitor, 2):
            if len(registro) != len(cabecalho):
                raise ValueError(f"{bruto.name}: largura inesperada no registro {numero}")
            originais += 1

    con.execute(f"""
        CREATE TEMP TABLE fonte_{tabela} AS
        SELECT * FROM read_csv(?, delim=';', header=true, all_varchar=true,
                               encoding=?, quote='"', escape='"',
                               strict_mode=true, ignore_errors=false)
    """, [str(arquivo), encoding])
    fonte = f"fonte_{tabela}"
    campos_vazios = " OR ".join(
        f"NULLIF(TRIM({campo}), '') IS NULL" for campo in atributos
    )
    resumo = con.execute(f"""
        SELECT COUNT(*), COUNT(DISTINCT {chave}),
               COUNT(*) FILTER (WHERE {chave} IS NULL),
               COUNT(*) FILTER (WHERE TRIM({chave}) = ''),
               COUNT(*) FILTER (WHERE NOT regexp_full_match({chave}, ?)),
               COUNT(*) FILTER (WHERE {campos_vazios})
        FROM {fonte}
    """, [f"[0-9]{{{largura}}}"]).fetchone()
    lidas, distintas, nulas, vazias, invalidas, atributos_vazios = resumo
    repetidas, excedentes = con.execute(f"""
        SELECT COUNT(*), COALESCE(SUM(total - 1), 0)
        FROM (SELECT COUNT(*) AS total FROM {fonte}
              WHERE NULLIF(TRIM({chave}), '') IS NOT NULL
              GROUP BY {chave} HAVING COUNT(*) > 1)
    """).fetchone()
    conflitos = []
    if tabela == "dim_ncm":
        conflitos = con.execute("""
            SELECT CO_SH4, LIST(DISTINCT NO_SH4_POR ORDER BY NO_SH4_POR)
            FROM fonte_dim_ncm GROUP BY CO_SH4
            HAVING COUNT(DISTINCT NO_SH4_POR) > 1 ORDER BY CO_SH4
        """).fetchall()

    print(json.dumps(dict(
        dimensao=tabela, linhas_originais=originais, linhas_lidas=lidas,
        chaves_distintas_na_fonte=distintas, chaves_nulas=nulas,
        chaves_vazias=vazias, chaves_invalidas=invalidas,
        chaves_repetidas_na_fonte=repetidas, linhas_excedentes_na_fonte=excedentes,
        atributos_vazios=atributos_vazios, conflitos_sh4=conflitos,
    ), ensure_ascii=False), flush=True)
    if (lidas != originais or not lidas or nulas or vazias or invalidas
            or atributos_vazios or conflitos or (tabela != "dim_ncm" and repetidas)):
        raise ValueError(f"{bruto.name}: validação da fonte reprovada")

    campos = ", ".join((chave, *atributos))
    distinct = "DISTINCT" if tabela == "dim_ncm" else ""
    con.execute(f"CREATE TEMP TABLE {tabela} AS SELECT {distinct} {campos} FROM {fonte}")
    linhas, chaves, nulas = con.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT {chave}), "
        f"COUNT(*) FILTER (WHERE {chave} IS NULL) FROM {tabela}"
    ).fetchone()
    encontrados = con.execute(
        f"SELECT {campos} FROM {tabela} WHERE {chave} IN (SELECT unnest(?)) "
        f"ORDER BY {chave}", [especiais]
    ).fetchall()
    print(json.dumps(dict(
        dimensao=tabela, linhas_preparadas=linhas, chaves_distintas=chaves,
        chaves_nulas=nulas, linhas_excedentes=linhas - chaves,
        codigos_conferidos=encontrados,
    ), ensure_ascii=False), flush=True)
    if linhas != distintas or linhas != chaves or nulas or {
        linha[0] for linha in encontrados
    } != set(especiais):
        raise ValueError(f"{bruto.name}: validação da dimensão reprovada")


MESTRES = (
    ("NCM_SH.csv", "dim_ncm", "CO_SH4", ("NO_SH4_POR",), 4, ["1005", "1201", "5201"]),
    ("PAIS.csv", "dim_paises", "CO_PAIS", ("NO_PAIS",), 3, ["000"]),
    ("UF_MUN.csv", "dim_municipios", "CO_MUN_GEO", ("NO_MUN_MIN", "SG_UF"), 7,
     ["9300000", "9999999"]),
)


def main():
    bucket = os.getenv("NATTER_S3_BUCKET", "").strip()
    prefixo = os.getenv("NATTER_S3_PREFIX", "").strip().strip("/")
    regiao = os.getenv("NATTER_AWS_REGION", "").strip()
    if not all((bucket, prefixo, regiao)):
        raise SystemExit(
            "Configure NATTER_S3_BUCKET, NATTER_S3_PREFIX e NATTER_AWS_REGION na sessão."
        )

    cabecalhos = run_path(str(Path(__file__).with_name("01_extract.py")))["CABECALHOS_MESTRES"]
    with TemporaryDirectory() as pasta, duckdb.connect() as con:
        for nome, *config in MESTRES:
            relativo = f"dados_mestres/{nome}"
            bruto = Path(pasta) / nome
            try:
                s3 = boto3.client("s3", region_name=regiao)
                objeto = s3.get_object(Bucket=bucket, Key=f"{prefixo}/{relativo}")
                with closing(objeto["Body"]) as corpo, bruto.open("wb") as destino:
                    copyfileobj(corpo, destino)
            except ClientError as erro:
                raise SystemExit(f"{relativo}: S3 {erro.response['Error']['Code']}") from None
            except BotoCoreError as erro:
                raise SystemExit(f"{relativo}: {type(erro).__name__}") from None
            tamanho = bruto.stat().st_size
            if tamanho == 0 or tamanho != objeto["ContentLength"]:
                raise SystemExit(f"{relativo}: tamanho recebido divergente")
            print(f"S3 {relativo} | bytes recebidos/esperados: {tamanho}/{objeto['ContentLength']}")
            preparar(con, bruto, cabecalhos[nome], *config)
    print("Três dimensões validadas a partir do S3.")


if __name__ == "__main__":
    main()
