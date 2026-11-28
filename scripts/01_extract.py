import csv
import ssl
import sys
from http.client import IncompleteRead
from pathlib import Path
from shutil import copyfileobj
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import truststore


ROOT_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT_DIR / "data" / "raw"

ANO_INICIAL = 2010
ANO_FINAL = 2026

URL_MUNICIPAIS = "https://balanca.mdic.gov.br/balanca/bd/comexstat-bd/mun"
URL_MESTRES = "https://balanca.mdic.gov.br/balanca/bd/tabelas"

CABECALHO_MUNICIPAL = [
    "CO_ANO", "CO_MES", "SH4", "CO_PAIS",
    "SG_UF_MUN", "CO_MUN", "KG_LIQUIDO", "VL_FOB",
]

CABECALHOS_MESTRES = {
    "NCM_SH.csv": [
        "CO_SH6", "NO_SH6_POR", "NO_SH6_ESP", "NO_SH6_ING",
        "CO_SH4", "NO_SH4_POR", "NO_SH4_ESP", "NO_SH4_ING",
        "CO_SH2", "NO_SH2_POR", "NO_SH2_ESP", "NO_SH2_ING",
        "CO_NCM_SECROM", "NO_SEC_POR", "NO_SEC_ESP", "NO_SEC_ING",
    ],
    "PAIS.csv": [
        "CO_PAIS", "CO_PAIS_ISON3", "CO_PAIS_ISOA3",
        "NO_PAIS", "NO_PAIS_ING", "NO_PAIS_ESP",
    ],
    "UF_MUN.csv": [
        "CO_MUN_GEO", "NO_MUN", "NO_MUN_MIN", "SG_UF",
    ],
}


def baixar_csv(url: str, destino: Path, cabecalho_esperado: list[str]) -> int:
    """Baixa o CSV, confere o tamanho e o cabeçalho e retorna o tamanho em bytes."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = destino.with_suffix(destino.suffix + ".part")
    contexto_tls = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    criou_temporario = False

    try:
        with urlopen(url, timeout=60, context=contexto_tls) as resposta:
            tamanho_esperado = resposta.headers.get("Content-Length")

            with temporario.open("xb") as arquivo:
                criou_temporario = True
                copyfileobj(resposta, arquivo)

        tamanho = temporario.stat().st_size

        if tamanho == 0:
            raise ValueError("O servidor retornou um arquivo vazio.")

        if tamanho_esperado is not None and tamanho != int(tamanho_esperado):
            raise ValueError(
                f"Download incompleto: {tamanho} bytes recebidos, "
                f"{tamanho_esperado} esperados."
            )

        with temporario.open("r", encoding="latin-1", newline="") as arquivo:
            leitor = csv.reader(arquivo, delimiter=";")
            cabecalho = next(leitor, None)

        if cabecalho != cabecalho_esperado:
            raise ValueError(f"Cabeçalho inesperado: {cabecalho!r}")

        temporario.replace(destino)
        criou_temporario = False
        return tamanho

    finally:
        if criou_temporario:
            try:
                temporario.unlink(missing_ok=True)
            except OSError as erro:
                print(
                    f"Não foi possível remover {temporario}: {erro}",
                    file=sys.stderr,
                )


def main() -> int:
    arquivos = []

    # Para cada ano, inclui uma exportação e uma importação.
    for ano in range(ANO_INICIAL, ANO_FINAL + 1):
        for fluxo in ("EXP", "IMP"):
            nome = f"{fluxo}_{ano}_MUN.csv"
            url = f"{URL_MUNICIPAIS}/{nome}"
            arquivos.append((nome, url, CABECALHO_MUNICIPAL))

    # Após percorrer todos os anos, inclui cada mestre uma única vez.
    for nome, cabecalho in CABECALHOS_MESTRES.items():
        url = f"{URL_MESTRES}/{nome}"
        arquivos.append((nome, url, cabecalho))

    esperados = {nome for nome, url, cabecalho in arquivos}
    if len(arquivos) != len(esperados):
        print("Há nomes duplicados na lista de downloads.", file=sys.stderr)
        return 1

    obtidos = set()
    falhas = {}

    for nome, url, cabecalho in arquivos:
        destino = RAW_DIR / nome
        print(f"Baixando {nome}...", flush=True)

        try:
            tamanho = baixar_csv(url, destino, cabecalho)
        except HTTPError as erro:
            motivo = f"HTTP {erro.code} ({erro.reason})"
        except URLError as erro:
            motivo = f"Erro de conexão: {erro.reason}"
        except TimeoutError:
            motivo = "Tempo limite excedido."
        except (IncompleteRead, OSError, ValueError, csv.Error) as erro:
            motivo = str(erro)
        else:
            obtidos.add(nome)
            print(f"OK: {nome} ({tamanho} bytes)")
            continue

        falhas[nome] = motivo
        print(f"Falha em {nome}: {motivo}", file=sys.stderr)

    pendentes = sorted(esperados - obtidos)

    print(f"\nArquivos esperados: {len(esperados)}")
    print(f"Obtidos e validados nesta execução: {len(obtidos)}")
    print(f"Pendentes: {len(pendentes)}")

    for nome in pendentes:
        print(f"  {nome}: {falhas[nome]}")

    return 1 if pendentes else 0


if __name__ == "__main__":
    raise SystemExit(main())