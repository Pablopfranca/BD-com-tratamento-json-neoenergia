# Módulo 2 — tratamento SQLite e API de leitura

Recebe os JSON gerados pelo **Módulo 1**, grava um banco relacional e **expõe esse banco por HTTP** para o **Módulo 4**.

Este módulo **não chama a API da Neoenergia** e **não importa código** do Módulo 1 nem do Módulo 4.

Há duas etapas independentes:

1. **Tratamento** — JSON → `data/neoenergia.sqlite` (biblioteca padrão: `sqlite3`, `json`).
2. **API HTTP** — FastAPI somente leitura sobre esse SQLite (`fastapi` + `uvicorn`).

## Layout esperado

Na máquina de desenvolvimento os módulos ficam lado a lado:

```text
Modulo1_API/                  ← pasta pai
  modulo1/                    ← ingestão (JSON em modulo1/data/output/)
  modulo2/                    ← este repositório
    data/neoenergia.sqlite    ← gerado localmente (não versionado)
  modulo4/                    ← frontend
```

O tratamento, por padrão, lê `../modulo1/data/output` e grava `data/neoenergia.sqlite` **dentro deste módulo**.

Clone este repositório **como pasta `modulo2`**, ao lado de `modulo1`. O código usa o pacote `modulo2` (`python -m modulo2.tratamento`); não rode `python tratamento.py` isolado (imports relativos).

## Instalação

```bash
cd modulo2
pip install -r requirements.txt
```

Da pasta pai:

```bash
pip install -r modulo2/requirements.txt
```

O tratamento funciona sem essas dependências. Elas são obrigatórias só para subir a API.

`data/` (SQLite, WAL e CSV legado) **não vai para o Git**.

---

## 1. Tratamento (JSON → SQLite)

### Pasta pai (recomendado)

```bash
cd Modulo1_API
python -m modulo2.tratamento
```

### Clone deste repositório no GitHub

Coloque o clone numa pasta chamada `modulo2` (irmã de `modulo1`) e rode **na pasta pai**:

```bash
python -m modulo2.tratamento --entrada modulo1/data/output
```

### Opções

```bash
python -m modulo2.tratamento --entrada caminho/json --banco caminho/neoenergia.sqlite
python -m modulo2.tratamento --append
```

- Padrão: **recria** o banco a cada carga (idempotente).
- `--append`: UPSERT sem apagar o arquivo existente.

### Entrada (saída do Módulo 1)

```text
ucs_payload_bruto.json
json/cadastro/<uc>.json
json/faturas/<uc>.json
json/consumo_grupo_a/<uc>.json
json/consumo_grupo_b/<uc>.json
```

Pastas alternativas (`historico_bruto/...`) também são aceitas se existirem.

---

## 2. API HTTP (somente leitura)

Não altera o SQLite. CORS liberado para `http://localhost:5173`.

### Pasta pai

```bash
cd Modulo1_API
python -m uvicorn modulo2.api:app --reload --port 8000
```

### Clone isolado (dentro de `modulo2`)

```bash
python -m uvicorn api:app --reload --port 8000
```

Confira: [http://localhost:8000/api/health](http://localhost:8000/api/health)

| Método | Caminho | Uso |
|---|---|---|
| GET | `/api/health` | Status e caminho do banco |
| GET | `/api/unidades` | Lista de UCs |
| GET | `/api/unidades/{id}` | Detalhe, endereço, métricas, demanda contratada |
| GET | `/api/unidades/{id}/historico` | Série mensal (consumo e demanda) |
| GET | `/api/contas-coletivas` | Contas coletivas |
| GET | `/api/contas-coletivas/{id}` | Detalhe da coletiva + UCs agregadas |

Se o SQLite ainda não existir, a API responde **503**. Rode o tratamento antes.

---

## Modelo de dados

| Tabela / visão | Uso |
|---|---|
| `conta_coletiva` | Agregadores da listagem |
| `uc` | UCs reais: `grupo_tensao`, `b_optante`, `classe_tarifaria` (`A`, `B`, `B_OPTANTE`) |
| `uc_cadastro` | Snapshot do cadastro (fase, flags, cliente, endereço) |
| `fatura` / `fatura_entrega` | Histórico e canal de entrega |
| `consumo_b` / `consumo_b_resumo` | kWh mensal Grupo B |
| `consumo_a_mensal` / `consumo_a_resumo` | Ponta/FP fundidos em 1 linha/mês |
| `carga_execucao` | Auditoria da última carga |
| `v_uc` | UC + cadastro + resumos tarifários |
| `v_consumo_mensal` | Série A / B / B_OPTANTE |
| `v_fatura` | Faturas para dashboard |

O JSON de Grupo A traz **duas linhas por mês** (ponta e fora-ponta). O banco guarda **uma**. Códigos de demanda sugerida (`SO`, `AD`) ficam em texto.

**B optante** é família B (`classe_tarifaria = B_OPTANTE`), mesmo quando o histórico veio da pasta `consumo_grupo_a`. Nessas UCs costuma não haver `dadosDemanda` (tarifa B3). Em `v_consumo_mensal` a origem é `B_OPTANTE`, não `A`.

SQLite: WAL, FKs, `WITHOUT ROWID` nas dimensões, índices em UC/grupo/status/competência.

## Módulos vizinhos

- **Módulo 1:** gera os JSON. Sem eles o tratamento não tem o que carregar.
- **Módulo 3 (ainda não existe):** usará o SQLite e/ou esta API para o estudo tarifário. Começar por `v_uc`, `v_consumo_mensal` e `v_fatura`.
- **Módulo 4:** frontend React. Consome esta API na porta 8000.
