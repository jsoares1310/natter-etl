"""Identidade do lote lido e evidência local da conferência."""

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def sha256_arquivo(caminho):
    with caminho.open("rb") as arquivo:
        return hashlib.file_digest(arquivo, "sha256").hexdigest()


def criar_manifesto(scripts, arquivos, esperados, referencia_sha256, versao_duckdb):
    if arquivos.keys() != esperados:
        raise ValueError("O manifesto não contém exatamente os arquivos esperados do lote.")

    regras = {}
    for nome in (
        "01_extract.py", "03_validate_dimensions.py", "03_validate_2010.py",
        "03_reconcile.sql", "postgres_load.py",
    ):
        texto = (scripts / nome).read_text(encoding="utf-8-sig")
        regras[nome] = hashlib.sha256(texto.encode("utf-8")).hexdigest()

    return {
        "versao": 1,
        "objetos_sha256": dict(sorted(arquivos.items())),
        "referencia_sha256": referencia_sha256,
        "regras_sha256": regras,
        "duckdb": versao_duckdb,
    }


def conferir_manifesto_historico(caminho, atual):
    historico = json.loads(caminho.read_text(encoding="utf-8"))
    if historico != atual:
        raise ValueError("O manifesto histórico informado diverge do lote conferido.")


def gravar_evidencia(caminho: Path, evidencia):
    conteudo = json.dumps(evidencia, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=caminho.parent, delete=False,
    ) as arquivo:
        temporario = Path(arquivo.name)
        try:
            arquivo.write(conteudo)
            arquivo.close()
            if os.name == "nt":
                temporario.rename(caminho)
            else:
                os.link(temporario, caminho)
        finally:
            arquivo.close()
            temporario.unlink(missing_ok=True)
