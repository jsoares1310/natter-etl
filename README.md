# Natter ETL

Projeto de ETL de dados do Comex Stat.

## Ambiente de desenvolvimento

- Python 3.14.5
- PostgreSQL 17
- Visual Studio Code
- Git

## Configuração do ambiente

Criar o ambiente virtual:

```powershell
py -m venv .venv
```

Ativar o ambiente virtual:

```powershell
.\.venv\Scripts\Activate.ps1
```

Instalar as dependências:

```powershell
python -m pip install -r requirements.txt
```

## Compatibilidade do SQLAlchemy

Durante a configuração no Windows, uma política de
Controle de Aplicativo bloqueou as extensões compiladas
do SQLAlchemy.

O problema foi resolvido instalando a versão em Python puro:

```powershell
python -m pip uninstall sqlalchemy -y
$env:DISABLE_SQLALCHEMY_CEXT = "1"
python -m pip install --no-cache-dir --no-binary=sqlalchemy sqlalchemy==2.1.9
```

Essa configuração alternativa é necessária caso
ocorra o mesmo bloqueio.

## Validação das dependências

```powershell
python -m pip check
```

## Etapa 01 — Extração do Comex Stat

Com a `.venv` ativa, execute `python .\scripts\01_extract.py` na raiz do projeto.

O script baixa para `data/raw/` os CSVs municipais de exportação e importação
de 2010 a 2026 e as tabelas `NCM_SH.csv`, `PAIS.csv` e `UF_MUN.csv`.
Cada download é gravado em um arquivo `.part`. Antes de substituir o CSV
definitivo, o script verifica o tamanho e o cabeçalho esperado. Essa validação
foi incluída após uma URL inválida retornar conteúdo PHP.

Uma nova execução tenta baixar novamente todos os 37 arquivos.