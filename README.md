# Natter ETL

Pipeline de comércio exterior municipal do Comex Stat para milho, soja e
algodão em SH4, de 2010 a outubro de 2026.

## Arquitetura e modelo relacional

Os CSVs municipais e os três cadastros do Comex Stat são copiados para o
S3. O DuckDB prepara as dimensões, filtra as movimentações por SH4 e
verifica a cardinalidade das junções. O SQLAlchemy com psycopg publica
as tabelas no PostgreSQL local. O Streamlit consulta essas tabelas.

| Tabela | Grão e identificação |
| --- | --- |
| `dim_ncm` | Uma posição SH4 por `co_sh4`, com descrição em português. |
| `dim_paises` | Um país por `co_pais`. |
| `dim_municipios` | Um município por `co_mun_geo`, com nome e UF. |
| `fato_exportacoes` | Uma linha mensal por SH4, país de destino e município. |
| `fato_importacoes` | Uma linha mensal por SH4, país de origem e município. |

Cada fato tem chave primária `(ano, mes, sh4, co_pais, co_mun)`,
chaves estrangeiras para os três cadastros e medidas de peso líquido em
quilogramas e valor FOB em dólares. O recorte é `1005` (milho), `1201`
(soja) e `5201` (algodão). Os códigos são textuais para preservar zeros
à esquerda. O município corresponde ao domicílio fiscal da empresa.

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

## Etapa 03 — Primeira carga no PostgreSQL

Execute na raiz do projeto com a `.venv` ativa e a sessão configurada para o
S3 conforme a Etapa 02. A referência independente do bloco C é o arquivo
`resumo_sh4.jsonl` identificado em [Validação do bloco D](docs/validacao_bloco_d.md).
O arquivo contém apenas os 102 agregados e diagnósticos do recorte. Seu
SHA-256 é conferido antes de processar o lote.

Use o banco dedicado `natter_etl` no PostgreSQL local. Se ele ainda não
existir, crie-o com o utilitário `createdb` do PostgreSQL. Defina `PGUSER` e,
se necessário, `PGPORT` na sessão. Forneça a senha por `PGPASSWORD`
temporariamente ou pelo mecanismo de autenticação local já configurado.

```powershell
# Executar somente se natter_etl ainda não existir
& "$env:ProgramFiles\PostgreSQL\17\bin\createdb.exe" -h 127.0.0.1 natter_etl

# Executar a primeira carga
.\.venv\Scripts\python.exe -X utf8 .\scripts\03_validate_2010.py --lote-completo --carregar-postgres
```

O script valida os 34 arquivos do S3 no DuckDB e prepara um Parquet
temporário por arquivo. Após as 408 comparações no DuckDB, cria as cinco
tabelas e insere dimensões e fatos em lotes na mesma transação. A primeira
carga exige que os cinco objetos de destino ainda não existam. O script
consulta o destino na mesma conexão e confirma a transação somente depois
de aprovar as 510 comparações, incluindo os 102 grupos do PostgreSQL.
Uma falha durante a transação reverte a criação das tabelas e as inserções.

Cada fato usa a chave composta `(ano, mes, sh4, co_pais, co_mun)`.
A UF fica em `dim_municipios` e é conferida contra a UF da fonte no DuckDB.
O modo de primeira carga termina se encontrar objetos de destino existentes.

Verificação independente da carga persistida:

```powershell
& "$env:ProgramFiles\PostgreSQL\17\bin\psql.exe" -X -P pager=off -h 127.0.0.1 -d natter_etl -f .\scripts\03_verificar_postgresql.sql
```

### Conferência do lote publicado

O modo de conferência usa uma transação PostgreSQL somente de leitura.
Ele compara todas as linhas das cinco tabelas nos dois sentidos e
reconcilia os 102 grupos do PostgreSQL com a referência independente.
O manifesto registra o SHA-256 dos 37 objetos por chave relativa,
das regras de transformação e da referência.

```powershell
.\.venv\Scripts\python.exe -X utf8 .\scripts\03_validate_2010.py --lote-completo --conferir-postgres --saida-evidencia .\data\conferencia_etapa03.json
```

Escolha um arquivo de saída novo em um diretório existente. O resultado
padrão é `equivalência dos dados preparados`. Use
`--manifesto-historico <arquivo.json>` somente com um manifesto confiável
preservado da publicação original. A evidência criada pela conferência
posterior registra equivalência com o conteúdo atual e não comprova os
bytes históricos da primeira carga.

### Testes de persistência em PostgreSQL descartável

Execute a partir da raiz do repositório. A suíte inicia uma instância
local temporária em porta livre, usa arquivos de teste e compara o
estado nas cinco tabelas. Ela exercita a primeira carga, a conferência
somente de leitura, o rollback após uma inserção e falhas de identidade
ou de comparação exata.

```powershell
$env:NATTER_TEST_ETAPA03_SOURCE = (Get-Location).Path
$env:NATTER_TEST_PG_BIN = Join-Path $env:ProgramFiles 'PostgreSQL/17/bin'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_postgres_etapa03.py -v
```

### Política para capturas revisadas

Uma captura revisada requer referência própria e um relatório de
inclusões, alterações e remoções nas cinco tabelas. Uma revisão parcial
deve ser combinada com os arquivos preservados dos demais recortes para
recompor o lote completo. A cobertura deve ser validada antes de
classificar uma chave ausente como remoção. Uma eventual substituição
integral exige aprovação da versão, do escopo e das remoções e deve
reconciliar o destino na mesma transação da escrita.

## Etapa 04 — Painel Streamlit

Com a primeira carga concluída, execute na raiz do repositório:

```powershell
.\.venv\Scripts\python.exe -m streamlit run .\app.py --server.address 127.0.0.1
```

Use o banco local dedicado `natter_etl` e mantenha a autenticação
PostgreSQL na sessão ou no mecanismo local configurado. O painel abre com
a evolução anual das exportações de milho de 2021 a 2025. Use **Anual** ou
**Mensal**, escolha FOB ou peso líquido e clique em **Consultar** para
aplicar os filtros. Os rankings de países e municípios reúnem os dez
maiores de cada fluxo na métrica escolhida, considerando todo o recorte.
O detalhe exibe até 200 registros recentes.

O lote de 2026 cobre janeiro a outubro. Para comparar 2025 e 2026 em
períodos equivalentes, selecione **Meses de cada ano** de 1 a 10. As
exportações de milho nos anos completos de 2024 e 2025 ilustram o efeito
da escolha da métrica. O valor FOB cresceu **4,9%**, de US$ 8,18 bilhões
para US$ 8,57 bilhões, e o peso líquido cresceu **3,0%**.

### Conferência dos indicadores

Selecione exportações de milho (SH4 `1005`) em 2010, meses de 1 a 12 e
mantenha país e município em **Todos**. Confira os totais de **1.236
registros**, **10.818.732.941 kg** e **US$ 2.214.738.258 FOB** contra a
referência do bloco C e a consulta independente abaixo. A soma dos pontos
mensais deve coincidir com o ponto anual na mesma métrica.

```sql
SELECT count(*) AS registros, sum(kg_liquido) AS kg_liquido,
       sum(vl_fob) AS vl_fob
FROM public.fato_exportacoes
WHERE ano = 2010 AND sh4 = '1005';
```

Para conferir o ranking de destinos por FOB no mesmo recorte, execute:

```sql
SELECT co_pais, sum(vl_fob) AS valor_fob
FROM public.fato_exportacoes
WHERE ano = 2010 AND sh4 = '1005'
GROUP BY co_pais
ORDER BY valor_fob DESC, co_pais
LIMIT 10;
```

Para conferir municípios, use `co_mun` no lugar de `co_pais`. Para peso
líquido, some `kg_liquido`. Para importações, consulte `fato_importacoes`.
A ordem dos rankings usa o código como desempate.

### Resultado da validação

A validação do painel no PostgreSQL local confirmou
`transaction_read_only = on`. Os pontos das séries anual e mensal
coincidiram com consultas SQL independentes em FOB e peso líquido.

| Recorte de milho (SH4 `1005`) | Registros | Peso líquido (kg) | Valor FOB (US$) |
| --- | ---: | ---: | ---: |
| Exportações de 2010 | 1.236 | 10.818.732.941 | 2.214.738.258 |
| Ambos os fluxos, janeiro a outubro de 2025 e de 2026 | 7.457 | 57.932.585.483 | 12.376.635.594 |
| Exportações de 2024 e 2025, anos completos | 10.242 | 80.761.395.515 | 16.751.266.101 |

No recorte de janeiro a outubro, as dez posições e os valores de cada
um dos oito rankings conferiram com o SQL. A comparação cobriu países e
municípios, exportações e importações, FOB e peso líquido. Entre os anos
completos de 2024 e 2025, o crescimento das exportações foi de **4,8564%**
em FOB e **3,0039%** em peso líquido.

O teste visual confirmou os gráficos anual e mensal, os rankings, a
indicação de meses equivalentes, os acentos e a mensagem de ausência de
movimentação em novembro e dezembro de 2026. Alguns rótulos longos ficam
cortados no eixo. O nome completo aparece ao passar o cursor sobre a barra.

## Etapa 05 — Preparação da entrega

Revise o código e o histórico antes de publicar. Mantenha os CSVs brutos,
os documentos privados do desafio, os arquivos de ambiente e as
credenciais fora do Git. A única exceção em `data/` é a referência
agregada do bloco C, com os bytes preservados pelo `.gitattributes`.

Depois de autorizada a publicação, verifique que os avaliadores conseguem
abrir o repositório, consultar o código e ver os commits. Se o repositório
for privado, use os acessos aprovados para a equipe responsável.
