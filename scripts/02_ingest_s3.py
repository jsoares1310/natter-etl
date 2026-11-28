"""Prévia, ingestão e conferência do lote bruto no S3."""
import argparse
import os
from pathlib import Path
from stat import S_ISREG
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT_DIR / "data" / "raw"

# Ao ampliar o período, atualizar também os limites em 01_extract.py.
ANO_INICIAL = 2010
ANO_FINAL = 2026


def inventariar(pasta: Path) -> list[tuple[Path, str, int]]:
    esperados = {}
    for ano in range(ANO_INICIAL, ANO_FINAL + 1):
        esperados[f"EXP_{ano}_MUN.csv"] = "exportacoes"
        esperados[f"IMP_{ano}_MUN.csv"] = "importacoes"
    for nome in ("NCM_SH.csv", "PAIS.csv", "UF_MUN.csv"):
        esperados[nome] = "dados_mestres"

    print(f"Pasta local: {pasta}")
    print("Grupo | Nome | Bytes | Caminho local")
    lote = []
    for nome, grupo in esperados.items():
        caminho = pasta / nome
        try:
            dados = caminho.stat()
        except FileNotFoundError:
            print(f"AUSENTE: {nome}")
            continue
        if not S_ISREG(dados.st_mode) or dados.st_size == 0:
            print(f"INVÁLIDO: {nome} (esperado arquivo com tamanho positivo)")
            continue
        lote.append((caminho, grupo, dados.st_size))
        print(f"{grupo} | {nome} | {dados.st_size} | {caminho}")

    parciais = []
    for caminho in sorted(pasta.rglob("*")):
        if caminho.is_dir():
            continue
        if caminho.suffix.lower() == ".part":
            parciais.append(caminho)
            print(f"PARCIAL: {caminho}")
        elif caminho.relative_to(pasta).as_posix() not in esperados:
            print(f"INESPERADO (fora do lote): {caminho}")

    for grupo in ("exportacoes", "importacoes", "dados_mestres"):
        tamanhos = [tamanho for _, categoria, tamanho in lote if categoria == grupo]
        print(f"{grupo}: {len(tamanhos)} arquivos, {sum(tamanhos)} bytes")
    total_bytes = sum(tamanho for _, _, tamanho in lote)
    print(f"Total: {len(lote)}/{len(esperados)} arquivos válidos, {total_bytes} bytes")

    if parciais:
        print("Confira se 01_extract.py está em execução. Se estiver, aguarde o fim. "
              "Se já terminou, investigue os arquivos .part antes de usar o lote.")
    if parciais or len(lote) != len(esperados):
        raise ValueError("Lote pendente.")
    print("Lote aprovado na prévia local.")
    return lote


def processar_s3(lote, modo):
    import boto3
    from boto3.exceptions import S3UploadFailedError
    from botocore.exceptions import BotoCoreError, ClientError

    bucket = os.getenv("NATTER_S3_BUCKET", "").strip()
    prefixo = os.getenv("NATTER_S3_PREFIX", "").strip().strip("/")
    regiao = os.getenv("NATTER_AWS_REGION", "").strip()
    if not all((bucket, prefixo, regiao)):
        raise ValueError("Configure NATTER_S3_BUCKET, NATTER_S3_PREFIX e NATTER_AWS_REGION.")

    s3 = boto3.client("s3", region_name=regiao)
    confirmados = 0
    total_bytes = 0
    for caminho, grupo, tamanho in lote:
        chave = f"{prefixo}/{grupo}/{caminho.name}"
        try:
            if modo == "enviar":
                s3.upload_file(str(caminho), bucket, chave)
            remoto = s3.head_object(Bucket=bucket, Key=chave)["ContentLength"]
            if remoto != tamanho:
                raise ValueError(f"local={tamanho}, remoto={remoto} bytes")
        except (OSError, ValueError, ClientError, BotoCoreError, S3UploadFailedError) as erro:
            print(f"FALHA: {chave}: {erro}", file=sys.stderr)
        else:
            confirmados += 1
            total_bytes += tamanho
            print(f"OK: {chave} ({tamanho} bytes)")

    print(f"Objetos confirmados: {confirmados}/{len(lote)}")
    print(f"Bytes confirmados: {total_bytes}")
    print(f"Pendentes: {len(lote) - confirmados}")
    return int(confirmados != len(lote))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modo", nargs="?", choices=("previa", "verificar", "enviar"),
                        default="previa", help="Padrão: prévia local.")
    modo = parser.parse_args().modo
    try:
        lote = inventariar(RAW_DIR)
        if modo == "previa":
            return 0
        return processar_s3(lote, modo)
    except (OSError, ValueError) as erro:
        print(erro, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
