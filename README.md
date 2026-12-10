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

### Disponibilizar na rede interna

A API serve também a tela (build do `modulo4`), então basta **um processo, uma porta**:

1. `cd modulo4 && npm install && npm run build` (gera `modulo4/dist`; refaça após mudar o frontend).
2. Execute `modulo2/iniciar_servidor.bat` (ou `python -m uvicorn modulo2.api:app --host 0.0.0.0 --port 8000` na pasta pai) e deixe a janela aberta.
3. Libere a porta no firewall (PowerShell como administrador): `New-NetFirewallRule -DisplayName "Demanda otima" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Domain,Private`.
4. Os outros PCs abrem `http://NOME-DO-PC:8000` (ou `http://IP:8000`).

O banco SQLite fica neste computador (não coloque em pasta de rede). A **ingestão** (`/api/ingestao/*`: login no portal e upload de PDF) só é aceita de `localhost`; para liberar na rede defina `DEMANDA_INGESTAO_REMOTA=1`. Não há login: exponha apenas em rede interna confiável.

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

## 2. API HTTP

Leitura do SQLite e **POST do estudo** (Módulo 3). CORS liberado para `http://localhost:5173`.

O GET de UCs/histórico **não grava**. O POST `/estudo` chama `modulo3.engine` e grava `estudo_demanda_otima`.

### Pasta pai

```bash
cd Modulo1_API
python -m uvicorn modulo2.api:app --reload --port 8000
```

### Clone isolado (dentro de `modulo2`)

```bash
python -m uvicorn api:app --reload --port 8000
```

Sem o pacote `modulo3` no `PYTHONPATH`, o POST do estudo responde **501**. Os GET continuam funcionando.

Confira: [http://localhost:8000/api/health](http://localhost:8000/api/health)

| Método | Caminho | Uso |
|---|---|---|
| GET | `/api/health` | Status, caminho do banco, se existe tabela de estudo |
| GET | `/api/unidades` | Lista de UCs |
| GET | `/api/unidades/{id}` | Detalhe, endereço, métricas, demanda contratada |
| GET | `/api/unidades/{id}/historico` | Série mensal (consumo e demanda, com `fonte`) |
| GET | `/api/unidades/{id}/divergencias` | Conferência PDF × API da unidade |
| GET | `/api/unidades/{id}/estudo` | Última competência do estudo (404 se não houver) |
| GET | `/api/unidades/{id}/estudo/historico` | Série do estudo |
| POST | `/api/unidades/{id}/estudo` | Recalcula o estudo (só Grupo A) |
| GET | `/api/unidades/{id}/estudo.csv` | Exporta a série em CSV |
| GET | `/api/contas-coletivas` | Contas coletivas |
| GET | `/api/contas-coletivas/{id}` | Detalhe da coletiva + UCs + `resumo` (quantidades, consumo e gasto médio) |
| GET | `/api/contas-coletivas/{id}/estudo` | Último estudo de cada UC A da conta + `economia` agregada e UCs `sem_estudo` |
| POST | `/api/contas-coletivas/{id}/estudo` | Recalcula todas as UCs A da conta (uma passada) |
| GET | `/api/tarifas` | Tarifas padrão (planilha v3.2) e vigências cadastradas |
| PUT | `/api/tarifas/{ano}/{mes}` | Cadastra/atualiza as tarifas vigentes a partir do mês/ano |
| DELETE | `/api/tarifas/{ano}/{mes}` | Exclui uma vigência |
| POST | `/api/tarifas/importar-aneel` | Importa as vigências da ANEEL (Dados Abertos) com gross-up de ICMS/PIS-COFINS; não substitui as manuais |
| POST | `/api/tarifas/importar-aneel/csv` | Mesma importação a partir do CSV baixado da ANEEL (upload `arquivo`) |
| POST | `/api/estudos/recalcular` | Refaz o estudo de todas as UCs Grupo A (após mudar tarifas) |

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
| `consumo_pdf_mensal` / `consumo_pdf_resumo` | Origem Módulo 1B (PDF), 1 linha/mês |
| `fatura_pdf` | Fatura completa do PDF (`campos_json` preserva tudo) |
| `divergencia_pdf_api` | Conferência PDF × API, 1 linha por campo |
| `carga_execucao` | Auditoria da última carga |
| `estudo_demanda_otima` | Gravada pelo Módulo 3 (não pelo tratamento) |
| `v_uc` | UC + cadastro + resumos tarifários |
| `v_consumo_mensal` | Série A / B / B_OPTANTE |
| `v_consumo_a_efetivo` | Grupo A com o **PDF como verdade** e a API como reserva |
| `v_fatura` | Faturas para dashboard |

O JSON de Grupo A traz **duas linhas por mês** (ponta e fora-ponta). O banco guarda **uma**. Códigos de demanda sugerida (`SO`, `AD`) ficam em texto.

**B optante** é família B (`classe_tarifaria = B_OPTANTE`), mesmo quando o histórico veio da pasta `consumo_grupo_a`. Nessas UCs costuma não haver `dadosDemanda` (tarifa B3). Em `v_consumo_mensal` a origem é `B_OPTANTE`, não `A`.

SQLite: WAL, FKs, `WITHOUT ROWID` nas dimensões, índices em UC/grupo/status/competência.

## Duas origens: API e PDF

O tratamento carrega **Módulo 1** (API) e **Módulo 1B** (PDF). A ligação usa
`uc.instalacao`: o JSON do PDF nomeia o arquivo com a instalação em 10 dígitos.

**O PDF é a fonte de verdade.** Motivo concreto: a API devolve, no campo de demanda
medida, a demanda **faturada**, que tem piso no contrato. Se o cliente usa menos que
o contratado, a API repete o contrato todo mês.

| Campo | API | PDF |
|---|---|---|
| Consumo ativo | faturado (com perda) | faturado **e** leitura crua do medidor |
| Demanda medida | na prática, a faturada | medida real do medidor |
| Demanda contratada | sim | sim |
| Tributos, encargos, leituras, medidor | não | sim |

Cada campo comparado gera uma linha em `divergencia_pdf_api` com severidade:

| Motivo | Severidade | Significado |
|---|---|---|
| `confere` | `ok` | Dentro da tolerância |
| `api_usou_contratada` | `critica` | A API entregou o contrato no lugar da medida |
| `api_usou_faturada` | `alerta` | A API entregou a demanda faturada |
| `valores_diferentes` | `alerta` | Divergência sem causa conhecida |
| `sem_valor_pdf` / `sem_valor_api` | `info` | Só uma origem tem o dado |

Tolerâncias: 1 kWh, 0,5 kW, R$ 0,05 ou 1% — o suficiente para absorver
arredondamento de fatura e perda de transformação.

Para ignorar o PDF: `python -m modulo2.tratamento --sem-pdf`.

## Módulos vizinhos

- **Módulo 1:** gera os JSON via API. Sem eles o tratamento não tem o que carregar.
- **Módulo 1B:** gera JSON a partir dos PDFs das faturas. Origem preferencial.
- **Módulo 3:** motor de demanda ótima. Grava `estudo_demanda_otima` no mesmo SQLite. A API dispara o cálculo no POST `/estudo`.
- **Módulo 4:** frontend React. Consome esta API na porta 8000.
