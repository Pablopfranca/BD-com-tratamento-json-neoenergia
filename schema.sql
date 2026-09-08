-- Neoenergia / COSERN — Modulo 2
-- Contrato de dados para o Modulo 3 (dashboard / otimizacao tarifaria).
-- SQLite 3: um arquivo, WAL, FKs ligadas na conexao.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Dimensoes
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS conta_coletiva (
    codigo_uc            TEXT PRIMARY KEY,
    nome_cliente         TEXT,
    contrato             TEXT,
    codigo_uc_aneel      TEXT,
    instalacao           TEXT,
    medidor              TEXT,
    dt_inicio            TEXT,
    dt_fim               TEXT,
    end_logradouro       TEXT,
    end_bairro           TEXT,
    end_municipio        TEXT,
    end_cep              TEXT,
    end_uf               TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS uc (
    codigo_uc            TEXT PRIMARY KEY,
    codigo_uc_aneel      TEXT,
    nome_cliente         TEXT,
    instalacao           TEXT,
    status               TEXT,
    grupo_tensao         TEXT,
    b_optante            INTEGER NOT NULL DEFAULT 0,
    -- A | B | B_OPTANTE  (optante e familia B, nao mistura com A)
    classe_tarifaria     TEXT NOT NULL DEFAULT 'B',
    historico_via_grupo_a INTEGER NOT NULL DEFAULT 0,
    contrato             TEXT,
    dt_inicio            TEXT,
    dt_fim               TEXT,
    medidor              TEXT,
    uc_coletiva          TEXT REFERENCES conta_coletiva(codigo_uc),
    is_grupo             TEXT,
    nome_grupo           TEXT,
    ind_mais_ucs         INTEGER NOT NULL DEFAULT 0,
    end_logradouro       TEXT,
    end_bairro           TEXT,
    end_municipio        TEXT,
    end_cep              TEXT,
    end_uf               TEXT,
    end_entrega_logradouro TEXT,
    end_entrega_bairro   TEXT,
    end_entrega_municipio TEXT,
    end_entrega_cep      TEXT,
    end_entrega_uf       TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_uc_coletiva ON uc(uc_coletiva);
CREATE INDEX IF NOT EXISTS idx_uc_grupo ON uc(grupo_tensao);
CREATE INDEX IF NOT EXISTS idx_uc_status ON uc(status);
CREATE INDEX IF NOT EXISTS idx_uc_optante ON uc(b_optante);
CREATE INDEX IF NOT EXISTS idx_uc_classe ON uc(classe_tarifaria);

-- Snapshot do GET /imoveis/ucs/{uc} (mais rico que a listagem).
CREATE TABLE IF NOT EXISTS uc_cadastro (
    codigo_uc            TEXT PRIMARY KEY REFERENCES uc(codigo_uc),
    codigo_uc_aneel      TEXT,
    instalacao           TEXT,
    medidor              TEXT,
    fase                 TEXT,
    data_ligacao         TEXT,
    situacao_codigo      TEXT,
    situacao_descricao   TEXT,
    situacao_data        TEXT,
    carga_instalada      REAL,
    cliente_codigo       TEXT,
    cliente_nome         TEXT,
    cliente_documento    TEXT,
    cliente_documento_tipo TEXT,
    cliente_email        TEXT,
    cliente_telefone     TEXT,
    cliente_atualizacao  TEXT,
    cliente_nascimento   TEXT,
    cliente_doc2         TEXT,
    cliente_doc2_tipo    TEXT,
    cliente_doc2_uf      TEXT,
    baixa_renda          INTEGER NOT NULL DEFAULT 0,
    fatura_email         INTEGER NOT NULL DEFAULT 0,
    data_certa           INTEGER NOT NULL DEFAULT 0,
    debito_automatico    INTEGER NOT NULL DEFAULT 0,
    fatura_braile        INTEGER NOT NULL DEFAULT 0,
    entrega_alternativa  INTEGER NOT NULL DEFAULT 0,
    debitos_vencidos     INTEGER NOT NULL DEFAULT 0,
    conta_minima         INTEGER NOT NULL DEFAULT 0,
    parcelamento_aberto  INTEGER NOT NULL DEFAULT 0,
    grande_cliente       INTEGER NOT NULL DEFAULT 0,
    irrigacao            INTEGER NOT NULL DEFAULT 0,
    fotovoltaico         INTEGER NOT NULL DEFAULT 0,
    vip7                 INTEGER NOT NULL DEFAULT 0,
    espelho              INTEGER NOT NULL DEFAULT 0,
    micro_mini_geracao   INTEGER NOT NULL DEFAULT 0,
    tarifa_branca        INTEGER NOT NULL DEFAULT 0,
    mini_micro           TEXT,
    utd                  TEXT,
    carga                TEXT,
    end_completo         TEXT,
    end_tipo_logradouro  TEXT,
    end_nome_logradouro  TEXT,
    end_numero           TEXT,
    end_complemento      TEXT,
    end_bairro           TEXT,
    end_municipio        TEXT,
    end_cep              TEXT,
    end_uf               TEXT,
    end_localidade       TEXT,
    end_cod_municipio    TEXT,
    end_cod_localidade   TEXT,
    end_localizacao      TEXT,
    end_localizacao_codigo TEXT,
    end_localizacao_descricao TEXT,
    end_entrega_completo TEXT,
    end_entrega_bairro   TEXT,
    end_entrega_municipio TEXT,
    end_entrega_cep      TEXT,
    end_entrega_uf       TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS fatura_entrega (
    codigo_uc                 TEXT PRIMARY KEY REFERENCES uc(codigo_uc),
    tipo_entrega_codigo       TEXT,
    tipo_entrega_descricao    TEXT,
    endereco_entrega          TEXT,
    tipo_arrecadacao_codigo   TEXT,
    tipo_arrecadacao_descricao TEXT,
    data_certa_valida         INTEGER NOT NULL DEFAULT 0,
    data_vencimento           TEXT,
    data_vencimento_rotulo    TEXT,
    data_corte                TEXT
) WITHOUT ROWID;

-- ---------------------------------------------------------------------------
-- Fatos
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS fatura (
    id                   INTEGER PRIMARY KEY,
    codigo_uc            TEXT NOT NULL REFERENCES uc(codigo_uc),
    numero_fatura        TEXT NOT NULL,
    mes_referencia       TEXT,
    ano                  INTEGER,
    mes                  INTEGER,
    competencia          TEXT,
    tipo_fatura          TEXT,
    tipo_fatura_codigo   TEXT,
    status_fatura        TEXT,
    origem_fatura        TEXT,
    situacao_comercial   TEXT,
    grupo_tensao         TEXT,
    tipo_arrecadacao     TEXT,
    tipo_entrega         TEXT,
    tipo_leitura         TEXT,
    tipo_doc             TEXT,
    uc_aneel             TEXT,
    valor_emissao        REAL,
    data_competencia     TEXT,
    data_emissao         TEXT,
    data_vencimento      TEXT,
    data_pagamento       TEXT,
    data_inicio_periodo  TEXT,
    data_fim_periodo     TEXT,
    emitido_fat_agrupadora INTEGER NOT NULL DEFAULT 0,
    nro_fat_agrupadora   TEXT,
    venc_fat_agrupada    TEXT,
    valor_fat_agrupada   REAL,
    codigo_cm            TEXT,
    numero_boleto_unico  TEXT,
    agrupador_conta_minima TEXT,
    valor_total_cm_agrupada REAL,
    aceita_pix           INTEGER NOT NULL DEFAULT 0,
    UNIQUE (codigo_uc, numero_fatura)
);

CREATE INDEX IF NOT EXISTS idx_fatura_uc_ym ON fatura(codigo_uc, ano, mes);
CREATE INDEX IF NOT EXISTS idx_fatura_venc ON fatura(data_vencimento);
CREATE INDEX IF NOT EXISTS idx_fatura_agrupadora ON fatura(nro_fat_agrupadora);
CREATE INDEX IF NOT EXISTS idx_fatura_status ON fatura(status_fatura);

CREATE TABLE IF NOT EXISTS consumo_b (
    id                   INTEGER PRIMARY KEY,
    codigo_uc            TEXT NOT NULL REFERENCES uc(codigo_uc),
    ano                  INTEGER NOT NULL,
    mes                  INTEGER NOT NULL,
    mes_referencia       TEXT,
    consumo_kwh          REAL,
    media_diaria_kwh     REAL,
    dias_periodo         INTEGER,
    numero_leitura       INTEGER,
    tipo_leitura         TEXT,
    data_leitura         TEXT,
    data_prox_leitura    TEXT,
    data_inicio_periodo  TEXT,
    data_fim_periodo     TEXT,
    valor_fatura         REAL,
    data_vencimento      TEXT,
    data_pagamento       TEXT,
    numero_fatura        TEXT,
    situacao_fatura      TEXT,
    status_fatura        TEXT,
    origem               TEXT,
    custo_disponibilidade INTEGER NOT NULL DEFAULT 0,
    indicativo_media     INTEGER NOT NULL DEFAULT 0,
    mensagem_media       TEXT,
    UNIQUE (codigo_uc, ano, mes, numero_fatura)
);

CREATE INDEX IF NOT EXISTS idx_consumo_b_uc_ym ON consumo_b(codigo_uc, ano, mes);

CREATE TABLE IF NOT EXISTS consumo_b_resumo (
    codigo_uc            TEXT PRIMARY KEY REFERENCES uc(codigo_uc),
    media_mensal_kwh     REAL
) WITHOUT ROWID;

-- Uma linha por UC/ano/mes: as duas faixas ponta/FP do JSON sao fundidas.
CREATE TABLE IF NOT EXISTS consumo_a_mensal (
    codigo_uc            TEXT NOT NULL REFERENCES uc(codigo_uc),
    ano                  INTEGER NOT NULL,
    mes                  INTEGER NOT NULL,
    num_doc_calculo      TEXT,
    data_calculo         TEXT,
    dia_fat              INTEGER,
    data_inicio_faixa    TEXT,
    data_fim_faixa       TEXT,
    consumo_ativa_p      REAL,
    consumo_ativa_fp     REAL,
    consumo_ativa_int    REAL,
    consumo_ativa_res    REAL,
    consumo_reativa_p    REAL,
    consumo_reativa_fp   REAL,
    consumo_reativa_res  REAL,
    demanda_medida_p     REAL,
    demanda_medida_fp    REAL,
    demanda_contratada_p REAL,
    demanda_contratada_fp REAL,
    reativo_p            REAL,
    reativo_fp           REAL,
    reativo_total        REAL,
    dem_reat_p           REAL,
    dem_reat_fp          REAL,
    dem_ativ_p           REAL,
    dem_ativ_fp          REAL,
    dem_ultrap_p         REAL,
    dem_ultrap_fp        REAL,
    ativa_fp_tu          REAL,
    ativa_fp_te          REAL,
    ativa_p_tu           REAL,
    ativa_p_te           REAL,
    reat_porcent         REAL,
    total_montante       REAL,
    data_vencimento      TEXT,
    data_pagamento       TEXT,
    PRIMARY KEY (codigo_uc, ano, mes)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS consumo_a_resumo (
    codigo_uc            TEXT PRIMARY KEY REFERENCES uc(codigo_uc),
    instalacao           TEXT,
    conta_contrato       TEXT,
    codigo_uc_aneel      TEXT,
    num_parceiro         TEXT,
    valor_instalado      REAL,
    total_anual          REAL,
    maior_consumo        REAL,
    menor_consumo        REAL,
    perfil_consumo       TEXT,
    modalidade           TEXT,
    dem_sugerida_ponta   TEXT,
    dem_sugerida_fp      TEXT,
    categoria            TEXT,
    tipo_conta           TEXT,
    sub_grupo            TEXT,
    tensao               TEXT,
    modalidade_uc        TEXT,
    status_uc            TEXT
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS carga_execucao (
    id                   INTEGER PRIMARY KEY,
    iniciado_em          TEXT NOT NULL,
    concluido_em         TEXT,
    n_coletiva           INTEGER,
    n_uc                 INTEGER,
    n_cadastro           INTEGER,
    n_fatura             INTEGER,
    n_consumo_b          INTEGER,
    n_consumo_a          INTEGER,
    pasta_entrada        TEXT
);

-- ---------------------------------------------------------------------------
-- Visoes para o Modulo 3
-- ---------------------------------------------------------------------------

CREATE VIEW IF NOT EXISTS v_uc AS
SELECT
    u.codigo_uc,
    u.status,
    u.grupo_tensao,
    u.b_optante,
    u.classe_tarifaria,
    CASE WHEN u.classe_tarifaria = 'A' THEN 'A' ELSE 'B' END AS familia_tarifaria,
    u.historico_via_grupo_a,
    u.uc_coletiva,
    u.nome_cliente,
    u.contrato,
    u.instalacao,
    u.medidor,
    u.codigo_uc_aneel,
    c.fase,
    c.situacao_codigo,
    c.situacao_descricao,
    c.data_ligacao,
    c.irrigacao,
    c.fotovoltaico,
    c.tarifa_branca,
    c.grande_cliente,
    c.micro_mini_geracao,
    c.carga_instalada,
    c.cliente_documento,
    COALESCE(c.end_municipio, u.end_municipio) AS municipio,
    COALESCE(c.end_uf, u.end_uf) AS uf,
    r.categoria,
    r.sub_grupo,
    r.tensao,
    r.modalidade_uc,
    r.dem_sugerida_ponta,
    r.dem_sugerida_fp,
    b.media_mensal_kwh
FROM uc u
LEFT JOIN uc_cadastro c ON c.codigo_uc = u.codigo_uc
LEFT JOIN consumo_a_resumo r ON r.codigo_uc = u.codigo_uc
LEFT JOIN consumo_b_resumo b ON b.codigo_uc = u.codigo_uc;

-- Serie unica de energia (kWh). Optante B usa historico A mas nao e Grupo A.
CREATE VIEW IF NOT EXISTS v_consumo_mensal AS
SELECT
    b.codigo_uc,
    'B' AS origem,
    b.ano,
    b.mes,
    SUM(b.consumo_kwh) AS energia_kwh,
    NULL AS energia_ponta_kwh,
    NULL AS energia_fp_kwh,
    NULL AS demanda_medida_p,
    NULL AS demanda_medida_fp,
    SUM(b.valor_fatura) AS valor
FROM consumo_b b
GROUP BY b.codigo_uc, b.ano, b.mes
UNION ALL
SELECT
    m.codigo_uc,
    CASE WHEN u.classe_tarifaria = 'B_OPTANTE' THEN 'B_OPTANTE' ELSE 'A' END AS origem,
    m.ano,
    m.mes,
    COALESCE(m.consumo_ativa_p, 0) + COALESCE(m.consumo_ativa_fp, 0) AS energia_kwh,
    m.consumo_ativa_p,
    m.consumo_ativa_fp,
    m.demanda_medida_p,
    m.demanda_medida_fp,
    m.total_montante
FROM consumo_a_mensal m
JOIN uc u ON u.codigo_uc = m.codigo_uc;

CREATE VIEW IF NOT EXISTS v_fatura AS
SELECT
    codigo_uc,
    numero_fatura,
    ano,
    mes,
    mes_referencia,
    tipo_fatura,
    tipo_fatura_codigo,
    status_fatura,
    situacao_comercial,
    valor_emissao,
    data_vencimento,
    data_pagamento,
    nro_fat_agrupadora,
    valor_fat_agrupada,
    aceita_pix
FROM fatura;
