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

## Etapa 02 — Ingestão dos arquivos brutos no Amazon S3

O script `scripts/02_ingest_s3.py` envia os CSVs de `data/raw/` para o
prefixo individual atribuído no S3 e permite conferir os objetos após o
envio. O lote de 2010 a 2026 contém 17 arquivos de exportação, 17 de
importação e 3 tabelas de referência. No S3, esses arquivos ficam,
respectivamente, em `exportacoes/`, `importacoes/` e `dados_mestres/`
dentro do prefixo individual.

### Configuração

Execute os comandos na raiz do projeto, com a `.venv` ativa e as
dependências do `requirements.txt` instaladas. Para os modos `verificar`
e `enviar`, as credenciais AWS fornecidas para o projeto devem estar
disponíveis ao Boto3. Na mesma sessão do PowerShell, defina o destino:

```powershell
$env:NATTER_S3_BUCKET = Read-Host "Nome do bucket"
$env:NATTER_S3_PREFIX = Read-Host "Prefixo individual atribuído"
$env:NATTER_AWS_REGION = Read-Host "Região AWS do bucket"
```

### Modos de execução

| Modo | Comando | Comportamento |
|---|---|---|
| `previa` | `python .\scripts\02_ingest_s3.py previa` | Confere o lote local e apresenta nomes, grupos e tamanhos. Funciona sem acesso à AWS e é o modo padrão quando nenhum argumento é informado. |
| `enviar` | `python .\scripts\02_ingest_s3.py enviar` | Envia os 37 arquivos e confere o tamanho de cada objeto na chave esperada. Uma nova execução reenvia o lote completo. |
| `verificar` | `python .\scripts\02_ingest_s3.py verificar` | Consulta as 37 chaves esperadas e compara o tamanho de cada objeto com o arquivo local, sem repetir o upload. |

Os três modos começam pela conferência de `data/raw/`. Um arquivo
obrigatório ausente, vazio ou um download parcial (`.part`) deixa o lote
pendente e interrompe a execução antes do acesso ao S3. Arquivos
inesperados são informados e ficam fora do lote.

### Resultado da validação

Em 28/11/2026, o modo `verificar` confirmou os 37 objetos nas chaves
esperadas. O tamanho de cada objeto coincidiu com o arquivo local. O resumo
da execução foi:

```text
Objetos confirmados: 37/37
Bytes confirmados: 2035964058
Pendentes: 0
```

O código de saída foi `0`.
