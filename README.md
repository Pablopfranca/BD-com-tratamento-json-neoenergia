# Módulo 2 — tratamento e SQLite

Lê os JSON crus do Módulo 1 e grava `data/neoenergia.sqlite` para o Módulo 3. Não chama a API e não importa código do Módulo 1.

Só a biblioteca padrão do Python (`sqlite3`, `json`). Sem pandas.

## Execução

Na pasta pai (`Modulo1_API`):

```bash
python -m modulo2.tratamento
```

Opções:

```bash
python -m modulo2.tratamento --entrada caminho/json --banco caminho/neoenergia.sqlite
python -m modulo2.tratamento --append
```

`--append` faz UPSERT sem apagar o arquivo. O padrão é recriar o banco a cada carga (idempotente e previsível).

Entrada esperada (saída do Módulo 1):

```text
ucs_payload_bruto.json
json/cadastro/<uc>.json
json/faturas/<uc>.json
json/consumo_grupo_a/<uc>.json
json/consumo_grupo_b/<uc>.json
```

## Modelo

| Tabela / visão | Uso |
|---|---|
| `conta_coletiva` | Agregadores da listagem |
| `uc` | Dimensão das UCs: `grupo_tensao` da API, `b_optante`, e `classe_tarifaria` (`A`, `B`, `B_OPTANTE`) |
| `uc_cadastro` | Snapshot do GET cadastro (fase, flags, cliente, endereço detalhado) |
| `fatura` / `fatura_entrega` | Histórico e canal de entrega |
| `consumo_b` / `consumo_b_resumo` | kWh mensal Grupo B |
| `consumo_a_mensal` / `consumo_a_resumo` | Ponta/FP já fundidos em 1 linha/mês |
| `carga_execucao` | Auditoria da última carga |
| `v_uc` | UC + cadastro + resumos tarifários |
| `v_consumo_mensal` | Série única A+B (energia, ponta/FP, demanda A) |
| `v_fatura` | Faturas para dashboard |

O JSON de Grupo A traz **duas linhas por mês** (ponta e fora-ponta). O banco guarda **uma**. Códigos de demanda sugerida (`SO`, `AD`) ficam em texto, não em número.

**B optante** pertence à família B (`classe_tarifaria = B_OPTANTE`), mesmo quando o Módulo 1 gravou o histórico na pasta `consumo_grupo_a`. Essas UCs costumam vir sem `dadosDemanda` (tarifa B3); isso não é erro de conversão. `v_consumo_mensal.origem` sai `B_OPTANTE`, não `A`.

SQLite: WAL, FKs, `WITHOUT ROWID` nas dimensões, índices em UC/grupo/status, competência de fatura e conta agrupadora.

## Módulo 3

Abrir `modulo2/data/neoenergia.sqlite` (modo WAL). Começar por `v_uc`, `v_consumo_mensal` e `v_fatura`. Não reler os JSON.
