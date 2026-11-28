Qual é a seção correta da base municipal?
A seção correta é a seção 2 — Base de dados detalhada por Município da empresa exportadora/importadora e Posição do Sistema Harmonizado (SH4), que disponibiliza arquivos anuais de exportação e importação em formato CSV, separados por ponto e vírgula.
Fonte: https://www.gov.br/mdic/pt-br/assuntos/comercio-exterior/estatisticas/base-de-dados-bruta

Qual é o ano mais recente?
    2026, com dados de janeiro a outubro na consulta de 28/11/2026.


Qual é a URL de um arquivo de exportação?
    https://balanca.mdic.gov.br/balanca/bd/comexstat-bd/mun/EXP_2010_MUN.csv

Qual é a URL de um arquivo de importação?
    https://balanca.mdic.gov.br/balanca/bd/comexstat-bd/mun/IMP_2010_MUN.csv

Existe um padrão que permite gerar os endereços?
    Sim. Os endereços de download seguem um padrão de nomenclatura, no qual apenas o tipo de operação (EXP ou IMP) e o ano de referência variam.


Quais são os links para os três dados mestres?
    Produtos(SH): https://balanca.mdic.gov.br/balanca/bd/tabelas/NCM_SH.csv

    Países: https://balanca.mdic.gov.br/balanca/bd/tabelas/PAIS.csv

    Municipios: https://balanca.mdic.gov.br/balanca/bd/tabelas/UF_MUN.csv


## Formato e granularidade dos arquivos municipais

Os arquivos de exportação e importação são CSVs separados por ponto e
vírgula, com cabeçalho na primeira linha. A leitura com `latin-1` funciona
nos dois arquivos municipais de 2010 e preserva os acentos dos três
arquivos mestres analisados.

Cada arquivo representa um fluxo (exportação ou importação). Dentro dele,
os dados estão agregados por ano, mês, posição SH4, país, UF e município
do domicílio fiscal da empresa.

| Campo | Significado | Tipo recomendado na leitura |
|---|---|---|
| `CO_ANO` | Ano de referência | Inteiro |
| `CO_MES` | Mês de referência | Texto de 2 dígitos, como `06` |
| `SH4` | Posição do Sistema Harmonizado | Texto de 4 dígitos, como `0207` |
| `CO_PAIS` | País de destino na exportação ou de origem na importação | Texto, preservando zeros à esquerda |
| `SG_UF_MUN` | Sigla da UF do município | Texto |
| `CO_MUN` | Código do município | Texto |
| `KG_LIQUIDO` | Peso líquido em quilogramas | Inteiro de 64 bits |
| `VL_FOB` | Valor FOB em dólares dos Estados Unidos | Inteiro de 64 bits |

## Chaves de relacionamento

| Dado mestre | Campo no CSV municipal | Campo correspondente no mestre | Descrição a utilizar |
|---|---|---|---|
| Países (`PAIS.csv`) | `CO_PAIS` | `CO_PAIS` | `NO_PAIS` |
| Municípios (`UF_MUN.csv`) | `CO_MUN` | `CO_MUN_GEO` | `NO_MUN_MIN` e `SG_UF` |
| Produtos (`NCM_SH.csv`) | `SH4` | `CO_SH4` | `NO_SH4_POR` |

Na conferência dos arquivos de exportação e importação de 2010, todos os
códigos de país, município e SH4 encontraram correspondência nos mestres.

Nos mestres analisados, `CO_PAIS` e `CO_MUN_GEO` são únicos. Já a tabela
de produtos contém 6.620 linhas e 1.274 códigos `CO_SH4` distintos.
Antes de relacioná-la ao arquivo municipal, é preciso preparar uma dimensão
com uma linha por SH4 e verificar se cada código possui uma descrição
consistente. Isso evita duplicar `KG_LIQUIDO` e `VL_FOB` na junção.