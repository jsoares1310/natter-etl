# Etapa 03 — Validação do bloco D

## Execução no S3

Em 29/11/2026, o responsável pelo projeto aprovou o controle de 2010 e relatou a aprovação da execução completa com os objetos reais do S3. O lote completo processou 34 de 34 arquivos municipais de exportação e importação, de 2010 a 2026, em 364,45 segundos. Os mestres vieram de `dados_mestres/NCM_SH.csv`, `dados_mestres/PAIS.csv` e `dados_mestres/UF_MUN.csv`, no prefixo individual.

| Dimensão | Linhas preparadas | Chaves distintas | Chaves nulas | Linhas excedentes |
|---|---:|---:|---:|---:|
| `dim_ncm` | 1.274 | 1.274 | 0 | 0 |
| `dim_paises` | 281 | 281 | 0 | 0 |
| `dim_municipios` | 5.570 | 5.570 | 0 | 0 |

O mestre SH passou pela normalização das aspas antes da leitura estrita. A projeção para SH4 consolidou pares idênticos de código e descrição, com zero conflitos. O recorte de fatos manteve `1005`, `1201` e `5201`. Os cadastros preservaram o país `000` e os municípios `9300000` e `9999999`.

## Reconciliação e cardinalidade

- Referência independente do bloco C em `data/validacao_bloco_c/execucao_20261129T015024379697Z/resumo_sh4.jsonl`.
- ID da execução `execucao_20261129T015024379697Z`.
- SHA-256 `0c6c48e88a1c34b6e2402d3f93af5f7a006d9e45c22a32747e3baaaa650d2899`.

| Estágio | Grupos aprovados | Diferenças em registros, kg ou FOB |
|---|---:|---:|
| Entrada | 102 | 0 |
| SH4 | 102 | 0 |
| País | 102 | 0 |
| Município | 102 | 0 |
| Total | 408 | 0 |

A aprovação exige zero linhas nas consultas de erros da referência, erros de estágios e exceções da comparação. Cada junção agrupa por `id_diagnostico` e conta a chave encontrada na dimensão. O script reprova o arquivo se houver fatos com zero ou múltiplas correspondências. A entrada reconciliada contém 169.944 fatos de exportação e 6.629 de importação. Com a execução aprovada, isso representa 176.573 correspondências únicas em cada dimensão e 529.719 nas três. Esses totais são derivados da referência e da condição de aprovação.

## Grão testado e aprovado

O teste contou colisões nas chaves `(ano, mes, SH4, CO_PAIS, CO_MUN, SG_UF_MUN)` e `(ano, mes, SH4, CO_PAIS, CO_MUN)`. As consultas rodaram em cada arquivo anual de cada fluxo sobre todos os seus fatos selecionados. Como o ano é validado por arquivo e cada fluxo terá sua própria tabela, uma colisão nessas chaves seria detectada no arquivo correspondente. Ambos os testes retornaram zero colisões. A comparação da UF de origem com a UF do cadastro municipal retornou zero ausências e zero divergências.

Cada fato tem uma linha mensal por SH4, país e município, com chave primária composta por ano, mês, SH4, país e município. O país representa destino na exportação e origem na importação. Peso líquido e valor FOB são as medidas. A UF fica disponível em `dim_municipios`, com a UF da fonte usada no controle de consistência durante o ETL.

## Primeira carga real no PostgreSQL

O responsável pelo projeto executou e aprovou a primeira carga com os objetos reais do S3 no banco dedicado `natter_etl`, usando PostgreSQL 17.12, SQLAlchemy 2.1.9 e psycopg 3.3.9. Foram processados 34 de 34 arquivos, sem falhas, em 358,28 segundos no DuckDB. Os testes retornaram zero UFs ausentes ou divergentes e zero colisões com ou sem UF.

Cada um dos cinco estágios (`entrada`, `sh4`, `pais`, `municipio` e `postgresql`) aprovou 102 grupos, sem erros de estágios, erros da referência ou exceções da comparação. A mensagem final foi `Primeira carga confirmada no PostgreSQL: 510 comparações.`

O responsável pelo projeto executou a [verificação independente](../scripts/03_verificar_postgresql.sql) no banco `natter_etl` em uma transação somente de leitura. As cardinalidades das cinco tabelas conferiram. As 13 restrições listadas estavam validadas, incluindo as cinco chaves primárias, as seis chaves estrangeiras e os dois controles de mês. Os códigos `000`, `9300000` e `9999999` estavam presentes.

| Fluxo | Grupos | Registros | Peso líquido (kg) | Valor FOB (US$) |
|---|---:|---:|---:|---:|
| Exportação | 51 | 169.944 | 1.695.904.346.932 | 661.902.630.307 |
| Importação | 51 | 6.629 | 31.894.135.702 | 8.192.417.010 |

Os totais dos dois fluxos coincidiram com a referência do bloco C. A auditoria retornou zero chaves repetidas, órfãos, medidas nulas e fatos fora do recorte.

## Conferência sem escrita e testes de persistência

A suíte integrada passou os cinco testes em 34,4 segundos em PostgreSQL
descartável, com S3 simulado. Os testes cobriram a primeira carga com
510 comparações, a conferência em `READ ONLY` com zero diferenças nas
cinco tabelas, a detecção de uma troca de chave com totais iguais, a
rejeição de arquivos incompatíveis com o manifesto histórico e o
rollback após uma inserção comprovada. Após a falha induzida, uma nova
conexão encontrou zero tabelas persistidas pela transação.

A conferência com os objetos reais do S3 e o banco do projeto foi
concluída. A sessão PostgreSQL confirmou `transaction_read_only=on`
com isolamento `repeatable read`. Foram aprovadas 510 comparações
integradas, incluindo os 102 grupos do PostgreSQL, e as cinco tabelas
tiveram zero linhas ausentes e zero linhas extras na comparação exata.
O manifesto registrou os hashes SHA-256 dos 37 objetos lidos e o hash
da referência independente. A evidência local está em
`data/conferencia_etapa03.json`.

O resultado foi **equivalência dos dados preparados**. A identificação
dos bytes da primeira carga exige um manifesto histórico confiável.

## Reprodução

Com a referência original disponível e a sessão PowerShell configurada conforme o README, execute na raiz do repositório:

```powershell
.\.venv\Scripts\python.exe -X utf8 .\scripts\03_validate_2010.py --lote-completo
```

O script mantém os mestres e agregados na conexão DuckDB e libera os dados temporários de cada CSV municipal antes do próximo arquivo. O controle de 2010 é o padrão quando a opção `--lote-completo` é omitida.
