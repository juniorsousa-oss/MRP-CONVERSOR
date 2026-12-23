from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from typing import Any

import pandas as pd

from conversores.semanas import hoje_setta, semana_operacional, interpretar_data_setta
from conversores.cadastro_fallback import recuperar_codigos

REVISAO_VALOR_REFERENCIA = 12

COLUNAS_OBRIGATORIAS = [
    "Projeto",
    "Código",
    "Descrição",
    "Última solicitação",
    "Qtd. necessária",
    "Qtd. atendida",
    "Resp. separação",
    "Data de separação",
    "Resp. conferência",
    "Data de conferência",
]

COLUNAS_SAIDA = [
    "COD_MRP",
    "Projeto",
    "Código",
    "Descrição",
    "Última solicitação",
    "Qtd. necessária",
    "Qtd. atendida",
    "Pendência",
    "Resp. separação",
    "Data de separação",
    "Resp. conferência",
    "Data de conferência",
    "DATA MRP",
    "DATA CM",
    "CONDIÇÃO",
    "SEMANA DE NECESSIDADE",
    "PERIODO DA SEMANA",
    "NECESSIDADE DA SEMANA",
    "VINCULAÇÃO DA DATA",
    "ORIGEM DO CÓDIGO",
    "DESCRIÇÃO REFERÊNCIA CADASTROS",
    # Campo comercial opcional de origem MES — sempre ao final para não
    # deslocar as colunas históricas do MRP.
    "Valor mínimo encontrado",
]


def _texto(valor: Any) -> str:
    if pd.isna(valor):
        return ""
    return str(valor).strip()


def _normalizar_cabecalho(valor: Any) -> str:
    texto = _texto(valor).upper()
    texto = "".join(
        ch for ch in unicodedata.normalize("NFD", texto)
        if unicodedata.category(ch) != "Mn"
    )
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto


def _letra_coluna(indice_zero: int) -> str:
    numero = indice_zero + 1
    letras = ""
    while numero:
        numero, resto = divmod(numero - 1, 26)
        letras = chr(65 + resto) + letras
    return letras


def _normalizar_codigo(valor: Any, tamanho: int, nome: str, erros: list[str], linha: int) -> str:
    texto = _texto(valor)
    if not texto:
        erros.append(f"Linha {linha}: {nome} vazio.")
        return ""
    if re.fullmatch(r"\d+\.0", texto):
        texto = texto[:-2]
    if not texto.isdigit():
        erros.append(f"Linha {linha}: {nome} inválido ({texto!r}); esperado somente números.")
        return ""
    if len(texto) > tamanho:
        erros.append(f"Linha {linha}: {nome} possui {len(texto)} dígitos; máximo permitido: {tamanho}.")
        return ""
    return texto.zfill(tamanho)


def _normalizar_op(valor: Any) -> str:
    texto = _texto(valor)
    if not texto:
        return ""
    if re.fullmatch(r"\d+\.0", texto):
        texto = texto[:-2]
    return texto.zfill(11) if texto.isdigit() and len(texto) <= 11 else texto


def _numero(serie: pd.Series) -> pd.Series:
    return pd.to_numeric(serie, errors="coerce").fillna(0)


def _data(serie: pd.Series) -> pd.Series:
    return serie.map(interpretar_data_setta)


def _data_exibicao(valor: Any):
    if pd.isna(valor):
        return ""
    return pd.Timestamp(valor).strftime("%d/%m/%Y")


def _nomes_unicos(grupo: pd.Series) -> str:
    nomes = []
    for valor in grupo:
        texto = _texto(valor)
        if texto and texto not in nomes:
            nomes.append(texto)
    return " | ".join(nomes)


def _primeiro_texto(grupo: pd.Series) -> str:
    for valor in grupo:
        texto = _texto(valor)
        if texto:
            return texto
    return ""


def _semana_operacional(valor: Any, hoje: date) -> tuple[str, str]:
    """Retorna ano-semana operacional, sem alterar a data original."""
    return semana_operacional(valor, hoje, sem_data_usa_hoje=True)


def _indice_coluna_por_cabecalho(df: pd.DataFrame, termos: list[str]) -> int | None:
    cabecalhos = [_normalizar_cabecalho(c) for c in df.columns]
    termos_norm = [_normalizar_cabecalho(t) for t in termos]
    for i, cab in enumerate(cabecalhos):
        if any(cab == termo for termo in termos_norm):
            return i
    for i, cab in enumerate(cabecalhos):
        if any(len(termo) >= 4 and termo in cab for termo in termos_norm):
            return i
    return None


def _parece_condicao(valor: Any) -> bool:
    texto = _normalizar_cabecalho(valor)
    if not texto or texto == "-":
        return False
    padroes = (
        "NORMAL",
        "SUSPENS",
        "FINALIZ",
        "CANCEL",
        "ENCERR",
        "BLOQUE",
        "PARALIS",
    )
    return any(p in texto for p in padroes)


def _detectar_coluna_condicao(base: pd.DataFrame) -> int | None:
    indice = _indice_coluna_por_cabecalho(base, ["CONDIÇÃO", "CONDICAO"])
    if indice is not None:
        serie = base.iloc[:, indice].map(_texto)
        if serie.ne("").any():
            return indice

    melhor_indice = None
    melhor_pontuacao = 0
    for i in range(base.shape[1]):
        serie = base.iloc[:, i].map(_texto)
        pontuacao = int(serie.map(_parece_condicao).sum())
        if pontuacao > melhor_pontuacao:
            melhor_indice = i
            melhor_pontuacao = pontuacao

    return melhor_indice if melhor_pontuacao > 0 else indice


def _mapa_for001(for001: pd.DataFrame, avisos: list[str]):
    if for001.shape[1] < 15:
        return None, [
            "FOR-001: não há colunas suficientes para localizar OP, DATA DE ENTREGA - CLIENTE, DT MRP e CONDIÇÃO."
        ]

    base = for001.copy()

    idx_op = _indice_coluna_por_cabecalho(
        base,
        ["ORDEM PRODUÇÃO", "ORDEM PRODUCAO", "ORDEM DE PRODUÇÃO", "ORDEM DE PRODUCAO", "OP"],
    )
    if idx_op is None:
        idx_op = 0

    idx_cliente = _indice_coluna_por_cabecalho(
        base,
        ["DATA DE ENTREGA - CLIENTE", "DATA DE ENTREGA CLIENTE", "DATA ENTREGA CLIENTE"],
    )
    if idx_cliente is None:
        idx_cliente = 12 if base.shape[1] > 12 else None

    idx_mrp = _indice_coluna_por_cabecalho(base, ["DT MRP", "DATA MRP"])
    if idx_mrp is None:
        idx_mrp = 13 if base.shape[1] > 13 else None

    idx_cond = _detectar_coluna_condicao(base)
    if idx_cond is None and base.shape[1] > 14:
        idx_cond = 14

    if idx_cliente is None:
        return None, ["FOR-001: não foi possível localizar a coluna DATA DE ENTREGA - CLIENTE."]
    if idx_mrp is None:
        return None, ["FOR-001: não foi possível localizar a coluna DT MRP."]
    if idx_cond is None:
        return None, ["FOR-001: não foi possível localizar a coluna CONDIÇÃO."]

    avisos.append(
        f"FOR-001: OP lida da coluna {_letra_coluna(idx_op)}, "
        f"DATA CLIENTE da coluna {_letra_coluna(idx_cliente)}, "
        f"DT MRP da coluna {_letra_coluna(idx_mrp)} e CONDIÇÃO da coluna {_letra_coluna(idx_cond)}."
    )

    base["_OP"] = base.iloc[:, idx_op].map(_normalizar_op)
    base["_DATA_CLIENTE"] = base.iloc[:, idx_cliente].map(interpretar_data_setta)
    base["_DT_MRP"] = base.iloc[:, idx_mrp].map(interpretar_data_setta)
    base["_CONDICAO"] = base.iloc[:, idx_cond].map(_texto).str.upper()
    base = base[base["_OP"] != ""].copy()

    registros = {}
    conflitos = 0
    for _, row in base.iterrows():
        op = row["_OP"]
        data_cliente = row["_DATA_CLIENTE"]
        dt_mrp = row["_DT_MRP"]
        cond = row["_CONDICAO"]
        atual = registros.get(op)
        if atual is None:
            registros[op] = {
                "data_cliente": data_cliente,
                "data_mrp": dt_mrp,
                "condicao": cond,
            }
            continue

        if not pd.isna(data_cliente) and (
            pd.isna(atual["data_cliente"]) or data_cliente != atual["data_cliente"]
        ):
            if not pd.isna(atual["data_cliente"]):
                conflitos += 1
            atual["data_cliente"] = data_cliente

        if not pd.isna(dt_mrp) and (
            pd.isna(atual["data_mrp"]) or dt_mrp != atual["data_mrp"]
        ):
            if not pd.isna(atual["data_mrp"]):
                conflitos += 1
            atual["data_mrp"] = dt_mrp

        if cond and cond != "-" and cond != atual["condicao"]:
            if atual["condicao"] and atual["condicao"] != "-":
                conflitos += 1
            atual["condicao"] = cond

    avisos.append(f"FOR-001: {len(registros):,} OP(s) válidas carregadas para vínculo.".replace(",", "."))
    if conflitos:
        avisos.append(
            f"FOR-001: {conflitos} ocorrência(s) de OP com mais de uma DATA CLIENTE/DT MRP/CONDIÇÃO; "
            "foi mantido o último registro válido encontrado."
        )
    return registros, []


def _mapa_for022(for022: pd.DataFrame, avisos: list[str]):
    if for022.shape[1] < 22:
        return None, ["FOR-022: são necessárias pelo menos 22 colunas para acessar A e V."]
    base = for022.copy()
    base["_OP"] = base.iloc[:, 0].map(_normalizar_op)
    base["_SEPARACAO"] = base.iloc[:, 21].map(interpretar_data_setta)
    base = base[base["_OP"] != ""].copy()

    registros = {}
    for _, row in base.iterrows():
        op = row["_OP"]
        separacao = row["_SEPARACAO"]
        atual = registros.get(op)
        if atual is None:
            registros[op] = separacao
        elif pd.isna(atual) and not pd.isna(separacao):
            registros[op] = separacao
        elif not pd.isna(separacao) and not pd.isna(atual) and separacao > atual:
            registros[op] = separacao

    avisos.append(f"FOR-022: {len(registros):,} OP(s) válidas carregadas para vínculo.".replace(",", "."))
    return registros, []


def _chave_fallback_op(op: Any) -> str:
    texto = _normalizar_op(op)
    if len(texto) != 11 or not texto.isdigit():
        return ""
    # Quando os sistemas divergem apenas no bloco intermediário da OP,
    # usamos PSY (6 primeiros dígitos) + sequencial final (3 últimos) como chave auxiliar.
    return texto[:6] + texto[-3:]


def _resolver_fallbacks_pcp(ops: list[str], mapa001: dict, mapa022: dict) -> dict[str, str]:
    indice001: dict[str, list[str]] = {}
    indice022: dict[str, list[str]] = {}

    for candidato in mapa001.keys():
        chave = _chave_fallback_op(candidato)
        if chave:
            indice001.setdefault(chave, []).append(candidato)

    for candidato in mapa022.keys():
        chave = _chave_fallback_op(candidato)
        if chave:
            indice022.setdefault(chave, []).append(candidato)

    fallbacks: dict[str, str] = {}
    for op in ops:
        if not op or (op in mapa001 and op in mapa022):
            continue
        chave = _chave_fallback_op(op)
        if not chave:
            continue
        candidatos_comuns = sorted(set(indice001.get(chave, [])) & set(indice022.get(chave, [])))
        if len(candidatos_comuns) == 1:
            fallbacks[op] = candidatos_comuns[0]

    return fallbacks


def processar_relatorio_geral(
    bruto: pd.DataFrame,
    for001: pd.DataFrame | None = None,
    for022: pd.DataFrame | None = None,
    cadastros: pd.DataFrame | None = None,
) -> dict[str, Any]:
    erros: list[str] = []
    avisos: list[str] = []

    faltantes = [col for col in COLUNAS_OBRIGATORIAS if col not in bruto.columns]
    if faltantes:
        erros.append("Colunas obrigatórias ausentes: " + ", ".join(faltantes))
        return {
            "tratado": pd.DataFrame(),
            "validacao": pd.DataFrame({"Status": ["ERRO"], "Mensagem": erros}),
            "erros": erros,
            "avisos": avisos,
            "metricas": {"linhas_brutas": len(bruto), "chaves_unicas": 0, "linhas_agrupadas": 0, "erros": len(erros)},
        }

    if for001 is None or for022 is None:
        erros.append("É obrigatório informar os relatórios FOR-001 e FOR-022.")
        return {
            "tratado": pd.DataFrame(),
            "validacao": pd.DataFrame({"Status": ["ERRO"], "Mensagem": erros}),
            "erros": erros,
            "avisos": avisos,
            "metricas": {"linhas_brutas": len(bruto), "chaves_unicas": 0, "linhas_agrupadas": 0, "erros": len(erros)},
        }

    mapa001, erros001 = _mapa_for001(for001, avisos)
    mapa022, erros022 = _mapa_for022(for022, avisos)
    erros.extend(erros001 + erros022)
    if erros:
        return {
            "tratado": pd.DataFrame(),
            "validacao": pd.DataFrame({"Status": ["ERRO"], "Mensagem": erros}),
            "erros": erros,
            "avisos": avisos,
            "metricas": {"linhas_brutas": len(bruto), "chaves_unicas": 0, "linhas_agrupadas": 0, "erros": len(erros)},
        }

    df = bruto.copy()
    df.columns = [str(c).strip() for c in df.columns]

    # Relatórios exportados podem conter linhas de separação/rodapé sem
    # qualquer material. Não são demandas e não devem bloquear a base inteira.
    # A regra é conservadora: qualquer descrição, quantidade não-zero,
    # data ou responsável preserva a linha para validação (erro explícito).
    sem_codigo = df["Código"].map(_texto).eq("")
    campos_textuais = [
        "Descrição", "Última solicitação", "Resp. separação",
        "Data de separação", "Resp. conferência", "Data de conferência",
    ]
    sem_outros_dados = pd.Series(True, index=df.index, dtype=bool)
    for coluna in campos_textuais:
        sem_outros_dados &= df[coluna].map(_texto).eq("")

    def _quantidade_vazia_ou_zero(serie: pd.Series) -> pd.Series:
        texto = serie.map(_texto).str.replace(",", ".", regex=False)
        return texto.eq("") | texto.str.fullmatch(r"0+(?:\.0+)?", na=False)

    linhas_estruturais = (
        sem_codigo
        & sem_outros_dados
        & _quantidade_vazia_ou_zero(df["Qtd. necessária"])
        & _quantidade_vazia_ou_zero(df["Qtd. atendida"])
    )
    if linhas_estruturais.any():
        linhas_originais = [int(indice) + 2 for indice in df.index[linhas_estruturais]]
        avisos.append(
            "Relatório Geral: "
            + str(len(linhas_originais))
            + " linha(s) sem código e sem dados de material foram ignoradas "
              "como separadores/rodapés (linhas "
            + ", ".join(map(str, linhas_originais[:20]))
            + (", ..." if len(linhas_originais) > 20 else "")
            + "). Nenhuma demanda com quantidade ou descrição foi descartada."
        )
        df = df.loc[~linhas_estruturais].copy()

    if df.empty:
        erros.append("Relatório Geral: nenhuma linha de material válida para processar.")
        return {
            "tratado": pd.DataFrame(),
            "validacao": pd.DataFrame(),
            "erros": erros,
            "avisos": avisos,
            "metricas": {"linhas_brutas": len(bruto), "chaves_unicas": 0, "linhas_agrupadas": 0, "erros": len(erros)},
        }

    # A recuperação usa apenas descrições da base CADASTROS oficial, preserva
    # o código original quando presente e registra a identificação provisória.
    trilha_cadastros: list[dict[str, Any]] = []
    sugestoes_cadastros: list[dict[str, Any]] = []
    if cadastros is not None and df["Código"].map(_texto).eq("").any():
        df, trilha_cadastros, sugestoes_cadastros = recuperar_codigos(df, cadastros)
    else:
        df["ORIGEM DO CÓDIGO"] = "RELATÓRIO GERAL"
        df["DESCRIÇÃO REFERÊNCIA CADASTROS"] = ""

    if trilha_cadastros:
        avisos.append(
            f"CADASTROS: {len(trilha_cadastros)} linha(s) com código "
            "recuperado provisoriamente; conferir antes de oficializar no ERP."
        )
    if sugestoes_cadastros:
        nao_resolvidas = sorted({item["Linha de origem"] for item in sugestoes_cadastros})
        avisos.append(
            f"CADASTROS: {len(nao_resolvidas)} linha(s) com múltiplas ou "
            "insuficientes correspondências; consulte os candidatos "
            "para avaliação administrativa."
        )


    # Qualquer problema de chave é localizado na linha original.
    # Linhas afetadas vão para uma base separada de auditoria, nunca
    # são publicadas como materiais do MRP com chaves falsas ou vazias.
    df["_LINHA_FONTE"] = df.index.to_series().astype("int64") + 2
    df["_PROJETO_FONTE"] = df["Projeto"].map(_texto)
    df["_CODIGO_FONTE"] = df["Código"].map(_texto)
    projetos, materiais, problemas_por_linha = [], [], []
    for indice, (projeto, codigo) in zip(df.index, zip(df["Projeto"], df["Código"])):
        pos = int(indice) + 2
        problemas: list[str] = []
        projetos.append(_normalizar_codigo(projeto, 11, "Projeto", problemas, pos))
        materiais.append(_normalizar_codigo(codigo, 8, "Código", problemas, pos))
        problemas_por_linha.append(" | ".join(problemas))

    df["Projeto"] = projetos
    df["Código"] = materiais
    df["_MOTIVO_INCONSISTENCIA"] = problemas_por_linha
    df["Última solicitação"] = _data(df["Última solicitação"])
    df["Data de separação"] = _data(df["Data de separação"])
    df["Data de conferência"] = _data(df["Data de conferência"])
    df["Qtd. necessária"] = _numero(df["Qtd. necessária"])
    df["Qtd. atendida"] = _numero(df["Qtd. atendida"])
    # Preço é um atributo opcional, não parte do cálculo das pendências.
    # O MES pode não entregar o campo; zero = sem cotação identificada.
    # Mantemos o preço apenas se a origem fornecer um valor não negativo.
    if "Valor mínimo encontrado" not in df.columns:
        df["Valor mínimo encontrado"] = 0.0
        avisos.append(
            "Relatório Geral: origem sem Valor mínimo encontrado; "
            "vunit do Protheus continuará vazio até haver cotação na fonte."
        )
    else:
        texto_preco = df["Valor mínimo encontrado"].fillna("").astype(str).str.strip()
        tem_virgula_e_ponto = texto_preco.str.contains(",", regex=False) & texto_preco.str.contains(".", regex=False)
        texto_preco.loc[tem_virgula_e_ponto] = (
            texto_preco.loc[tem_virgula_e_ponto].str.replace(".", "", regex=False)
        )
        texto_preco = texto_preco.str.replace(",", ".", regex=False)
        preços = pd.to_numeric(texto_preco, errors="coerce")
        invalidos = (texto_preco.ne("") & preços.isna()) | preços.lt(0)
        if invalidos.any():
            avisos.append(
                f"Relatório Geral: {int(invalidos.sum())} valor(es) mínimos "
                "inválidos na origem; ignorados, sem alterar necessidades."
            )
        df["Valor mínimo encontrado"] = preços.where(~invalidos, 0).fillna(0)

    # A referência W é um campo comercial distinto do preço mínimo X.
    # Não criar uma coluna de referência artificial em arquivos antigos.
    tem_valor_referencia = "Valor referência" in df.columns
    if tem_valor_referencia:
        texto = df["Valor referência"].fillna("").astype(str).str.strip()
        misto = texto.str.contains(",", regex=False) & texto.str.contains(".", regex=False)
        texto.loc[misto] = texto.loc[misto].str.replace(".", "", regex=False)
        referencia = pd.to_numeric(texto.str.replace(",", ".", regex=False), errors="coerce")
        invalidos = (texto.ne("") & referencia.isna()) | referencia.lt(0)
        if invalidos.any():
            avisos.append(f"Relatório Geral: {int(invalidos.sum())} valor(es) de referência inválidos.")
        df["Valor referência"] = referencia.where(~invalidos, 0).fillna(0)
    else:
        avisos.append("Relatório Geral: coluna Valor referência não disponível na origem.")

    linhas_invalidas = df["_MOTIVO_INCONSISTENCIA"].ne("")
    quarentena = df.loc[linhas_invalidas].copy()
    if not quarentena.empty:
        quarentena["Pendência"] = (
            quarentena["Qtd. necessária"] - quarentena["Qtd. atendida"]
        )
        quarentena["Status"] = "PENDENTE DE REGULARIZAÇÃO"
        quarentena = quarentena.rename(
            columns={
                "_LINHA_FONTE": "Linha de origem",
                "_PROJETO_FONTE": "Projeto informado",
                "_CODIGO_FONTE": "Código informado",
                "_MOTIVO_INCONSISTENCIA": "Motivo",
            }
        )
        campos_auditoria = [
            "Linha de origem", "Projeto informado", "Código informado",
            "Descrição", "Qtd. necessária", "Qtd. atendida", "Pendência",
            "Última solicitação", "Motivo", "Status",
            "ORIGEM DO CÓDIGO", "DESCRIÇÃO REFERÊNCIA CADASTROS",
        ]
        quarentena = quarentena[campos_auditoria].copy()
        qtd_pendente = float(quarentena["Pendência"].sum())
        avisos.append(
            f"ATENÇÃO: {len(quarentena)} linha(s) com chave de material "
            "inválida foram isoladas para conferência, sem bloquear "
            f"os demais materiais; pendência fora do MRP = {qtd_pendente:g} unidade(s). "
            "Consulte INCONSISTÊNCIAS DO RELATÓRIO GERAL."
        )

    df = df.loc[~linhas_invalidas].copy()
    if df.empty:
        erros.append(
            "Nenhum material com Projeto e Código válidos foi encontrado. "
            "Publicação interrompida para não substituir a base por dados vazios."
        )
        return {
            "tratado": pd.DataFrame(), "validacao": pd.DataFrame(),
            "inconsistencias": quarentena, "erros": erros, "avisos": avisos,
            "sugestoes_cadastro": pd.DataFrame(sugestoes_cadastros),
            "codigos_provisorios": pd.DataFrame(trilha_cadastros),
            "metricas": {"linhas_brutas": len(bruto), "linhas_agrupadas": 0, "erros": len(erros)},
        }

    df["COD_MRP"] = df["Projeto"] + "_" + df["Código"]

    duplicadas = int(df.duplicated("COD_MRP", keep=False).sum())
    grupos_duplicados = int(df.loc[df.duplicated("COD_MRP", keep=False), "COD_MRP"].nunique())
    if duplicadas:
        avisos.append(
            f"{duplicadas} linha(s) pertencem a {grupos_duplicados} COD_MRP duplicado(s) e foram agrupadas; "
            "nenhuma foi simplesmente excluída."
        )

    # Revisão 9 — contrato MES 16/11: cada linha/lote representa uma
    # parcela da necessidade, atendimento e pendência. Somar I/J/K.
    # Arquivos históricos de 13/11 com K cumulativa continuam aceitos
    # SOMENTE quando o saldo da última linha da solicitação fechar.
    chaves_solicitacao = ["COD_MRP", "Última solicitação"]
    grupo_solicitacao = df.groupby(chaves_solicitacao, sort=False, dropna=False)
    tem_pendencia_origem = "Qtd. pendências" in df.columns
    modo_pendencia = "LEGADO_SEM_K"
    if (df["Qtd. necessária"] < 0).any() or (df["Qtd. atendida"] < 0).any():
        erros.append("Relatório Geral: quantidade necessária ou atendida negativa; fonte não publicada.")
        return {
            "tratado": pd.DataFrame(), "validacao": pd.DataFrame(),
            "inconsistencias": quarentena, "erros": erros, "avisos": avisos,
            "metricas": {"linhas_brutas": len(bruto), "erros": len(erros)},
        }
    if tem_pendencia_origem:
        texto_pendencia = df["Qtd. pendências"].map(_texto)
        valores_pendencia = pd.to_numeric(df["Qtd. pendências"], errors="coerce")
        invalidas = texto_pendencia.eq("") | valores_pendencia.isna() | (valores_pendencia < 0)
        if invalidas.any():
            linhas = df.loc[invalidas, "_LINHA_FONTE"].head(10).tolist()
            erros.append(
                "Relatório Geral: Qtd. pendências ausente, inválida ou negativa "
                f"nas linhas {linhas}. Fonte não publicada."
            )
            return {
                "tratado": pd.DataFrame(), "validacao": pd.DataFrame(),
                "inconsistencias": quarentena, "erros": erros, "avisos": avisos,
                "metricas": {"linhas_brutas": len(bruto), "erros": len(erros)},
            }
        df["Qtd. pendências"] = valores_pendencia
        necessidade_por_solicitacao = grupo_solicitacao["Qtd. necessária"].sum()
        atendimento_por_solicitacao = grupo_solicitacao["Qtd. atendida"].sum()
        delta_linha = (
            df["Qtd. necessária"] - df["Qtd. atendida"] - df["Qtd. pendências"]
        ).abs()
        if bool((delta_linha <= 0.000001).all()):
            pendencia_final_por_solicitacao = (
                grupo_solicitacao["Qtd. pendências"].sum()
            )
            modo_pendencia = "NOVO_16_11_POR_LINHA"
            avisos.append(
                "Relatório Geral 16/11: necessidades, atendimentos e pendências "
                "somados por linha/lote, agrupados por OP + produto + solicitação."
            )
        else:
            # Layout histórico cumulativo: última linha FÍSICA da solicitação.
            pendencia_final_por_solicitacao = (
                df.groupby(chaves_solicitacao, sort=False, dropna=False)
                .tail(1).set_index(chaves_solicitacao)["Qtd. pendências"]
            )
            modo_pendencia = "LEGADO_13_11_SALDO_FINAL"
            avisos.append(
                "Relatório Geral legado 13/11: última pendência por solicitação; "
                "pendências intermediárias não foram somadas."
            )
        esperado = (
            necessidade_por_solicitacao - atendimento_por_solicitacao
        ).clip(lower=0)
        delta = (
            pendencia_final_por_solicitacao.reindex(esperado.index) - esperado
        ).abs()
        divergencias_pendencia = int((delta > 0.000001).sum())
        if divergencias_pendencia:
            erros.append(
                "Relatório Geral: "
                f"{divergencias_pendencia} solicitação(ões) cuja pendência não fecha "
                "no padrão por linha (16/11) ou na última pendência do "
                "padrão legado (13/11). Fonte não publicada."
            )
            return {
                "tratado": pd.DataFrame(), "validacao": pd.DataFrame(),
                "inconsistencias": quarentena, "erros": erros, "avisos": avisos,
                "metricas": {"linhas_brutas": len(bruto), "erros": len(erros)},
            }
        necessidade_divergente = pd.Series(dtype="int64")
    else:
        # Compatibilidade para relatórios/API sem a coluna K:
        # valores positivos identicos em varias linhas representam a
        # necessidade repetida por lote no layout antigo. Se há linhas
        # de necessidade zero, a necessidade e registrada por movimentos.
        ambiguas = grupo_solicitacao["Qtd. necessária"].apply(
            lambda x: len(x) > 1 and len(x[x > 0]) > 1
            and (bool((x == 0).any()) or x[x > 0].nunique() > 1)
        )
        if bool(ambiguas.any()):
            erros.append(
                "Relatório Geral: "
                f"{int(ambiguas.sum())} solicitação(ões) têm necessidades diferentes "
                "para a mesma OP, produto e data, sem coluna Qtd. pendências "
                "para identificar se há repetição de necessidade. Fonte não publicada."
            )
            return {
                "tratado": pd.DataFrame(), "validacao": pd.DataFrame(),
                "inconsistencias": quarentena, "erros": erros, "avisos": avisos,
                "metricas": {"linhas_brutas": len(bruto), "erros": len(erros)},
            }

        def necessidade_legada(values):
            positivos = values[values > 0]
            if len(positivos) > 1 and positivos.nunique() == 1 and not (values == 0).any():
                return float(positivos.iloc[0])
            return float(values.sum())

        necessidade_por_solicitacao = (
            grupo_solicitacao["Qtd. necessária"].apply(necessidade_legada)
        )
        atendimento_por_solicitacao = grupo_solicitacao["Qtd. atendida"].sum()
        pendencia_final_por_solicitacao = (
            necessidade_por_solicitacao - atendimento_por_solicitacao
        ).clip(lower=0)
        necessidade_divergente = pd.Series(dtype="int64")
        novos_lotes = int(
            grupo_solicitacao["Qtd. necessária"]
            .apply(lambda x: len(x) > 1 and bool((x == 0).any()) and bool((x > 0).any()))
            .sum()
        )
        if novos_lotes:
            avisos.append(
                f"Relatório Geral sem coluna K: {novos_lotes} solicitação(ões) "
                "com necessidade positiva + linhas de lote com zero; "
                "necessidade somada e pendência calculada por diferença."
            )

    necessidade_total = necessidade_por_solicitacao.groupby(level=0, sort=False).sum()
    pendencia_total = pendencia_final_por_solicitacao.groupby(level=0, sort=False).sum()
    df["_NECESSIDADE_TOTAL_OP_PRODUTO"] = df["COD_MRP"].map(necessidade_total)
    df["_PENDENCIA_TOTAL_OP_PRODUTO"] = df["COD_MRP"].map(pendencia_total)
    quantidade_solicitacoes = necessidade_por_solicitacao.groupby(level=0, sort=False).size()
    ops_multiplas_solicitacoes = int((quantidade_solicitacoes > 1).sum())
    if ops_multiplas_solicitacoes:
        avisos.append(
            "Relatório Geral: "
            f"{ops_multiplas_solicitacoes} OP-produto possuem solicitações "
            "em datas distintas; necessidades e pendências finais "
            "foram somadas sem compensação entre solicitações."
        )

    agrupado = (
        df.groupby("COD_MRP", sort=False, dropna=False)
        .agg(
            Projeto=("Projeto", "first"),
            Código=("Código", "first"),
            Descrição=("Descrição", _primeiro_texto),
            **{
                "Última solicitação": ("Última solicitação", "max"),
                # Uma necessidade por solicitacao; sem duplicar atendimentos.
                "Qtd. necessária": ("_NECESSIDADE_TOTAL_OP_PRODUTO", "first"),
                "_PENDENCIA_FINAL": ("_PENDENCIA_TOTAL_OP_PRODUTO", "first"),
                "Qtd. atendida": ("Qtd. atendida", "sum"),
                # O preço é por unidade do material. Lotes/OPs sem preço
                # (zero) não anulam um preço positivo informado.
                "Valor mínimo encontrado": (
                    "Valor mínimo encontrado",
                    lambda v: float(v[v > 0].min()) if (v > 0).any() else 0.0,
                ),
                **({"Valor referência": (
                    "Valor referência",
                    lambda v: float(v[v > 0].min()) if (v > 0).any() else 0.0,
                )} if tem_valor_referencia else {}),
                "Resp. separação": ("Resp. separação", _nomes_unicos),
                "Data de separação": ("Data de separação", "max"),
                "Resp. conferência": ("Resp. conferência", _nomes_unicos),
                "Data de conferência": ("Data de conferência", "max"),
                "ORIGEM DO CÓDIGO": ("ORIGEM DO CÓDIGO", _nomes_unicos),
                "DESCRIÇÃO REFERÊNCIA CADASTROS": ("DESCRIÇÃO REFERÊNCIA CADASTROS", _primeiro_texto),
            },
        )
        .reset_index()
    )

    # Sobre-atendimento e sinalizado para auditoria. A pendencia final
    # e computada por solicitacao, sem permitir saldos negativos.
    sobre_atendimentos = agrupado["Qtd. atendida"] > agrupado["Qtd. necessária"] + 1e-9
    if sobre_atendimentos.any():
        avisos.append(
            "CONFERÊNCIA DE NECESSIDADE: "
            f"{int(sobre_atendimentos.sum())} OP-produto apresentam atendimento "
            "superior à SOMA das necessidades por data. Pendência limitada "
            "a zero; conferir a origem antes de aprovar o fechamento."
        )
    # Novo layout: soma das parcelas; legado: soma dos saldos finais.
    agrupado["Pendência"] = agrupado.pop("_PENDENCIA_FINAL")
    agrupado["_OP"] = agrupado["Projeto"].map(_normalizar_op)

    ops_unicas = [op for op in agrupado["_OP"].dropna().unique().tolist() if op]
    fallbacks = _resolver_fallbacks_pcp(ops_unicas, mapa001, mapa022)
    agrupado["_OP_PCP"] = agrupado["_OP"].map(lambda op: fallbacks.get(op, op))

    for op_origem, op_pcp in sorted(fallbacks.items()):
        avisos.append(
            f"Vínculo auxiliar de OP: {op_origem} não foi encontrada exatamente nos dois PCPs; "
            f"foi vinculada a {op_pcp} por PSY + sequencial final, com correspondência única em FOR-001 e FOR-022."
        )

    def resolver_data_mrp(op: str):
        if not op or op not in mapa001:
            return pd.NaT, "SEM DATA"
        registro = mapa001.get(op, {})
        data_mrp = registro.get("data_mrp", pd.NaT)
        if not pd.isna(data_mrp):
            return data_mrp, "DATA MRP"
        data_cliente = registro.get("data_cliente", pd.NaT)
        if not pd.isna(data_cliente):
            return data_cliente, "DATA CLIENTE"
        return pd.NaT, "SEM DATA"

    datas_resolvidas = agrupado["_OP_PCP"].map(resolver_data_mrp)
    agrupado["_DATA_MRP_RESOLVIDA"] = datas_resolvidas.map(lambda x: x[0])
    agrupado["VINCULAÇÃO DA DATA"] = datas_resolvidas.map(lambda x: x[1])

    agrupado["CONDIÇÃO"] = agrupado["_OP_PCP"].map(
        lambda op: mapa001.get(op, {}).get("condicao", "") if op and op in mapa001 else "NI"
    )
    agrupado["CONDIÇÃO"] = agrupado["CONDIÇÃO"].map(lambda x: _texto(x) or "NI")

    agrupado["DATA CM"] = agrupado["_OP_PCP"].map(
        lambda op: mapa022.get(op, pd.NaT) if op else pd.NaT
    )

    hoje = hoje_setta()
    # Mantém a data original do PCP no relatório, antecipando somente
    # o cálculo da SEMANA DE NECESSIDADE em 30 dias corridos.
    # Datas de necessidade vencidas/ausentes continuam na semana atual.
    datas_necessidade = agrupado["_DATA_MRP_RESOLVIDA"].map(
        lambda valor: valor - pd.Timedelta(days=30) if pd.notna(valor) else pd.NaT
    )
    semanas = datas_necessidade.map(lambda valor: _semana_operacional(valor, hoje))
    agrupado["SEMANA DE NECESSIDADE"] = semanas.map(lambda x: x[0])
    agrupado["PERIODO DA SEMANA"] = semanas.map(lambda x: x[1])

    # Todos os produtos recebem semana. A data exibida permanece a data de origem,
    # mas uma data vencida ou ausente é enquadrada na semana atual para o cálculo do MRP.
    agrupado["NECESSIDADE DA SEMANA"] = (
        agrupado.groupby(["Código", "SEMANA DE NECESSIDADE"])["Pendência"].transform("sum")
    )

    sem_op = agrupado["_OP_PCP"].eq("") | ~agrupado["_OP_PCP"].isin(mapa001.keys())
    if sem_op.any():
        avisos.append(
            f"{int(sem_op.sum())} linha(s) do Relatório Geral não tiveram a OP identificada no FOR-001; "
            "DATA MRP = NI, CONDIÇÃO = NI e a semana foi posicionada na semana atual."
        )

    sem_data = agrupado["VINCULAÇÃO DA DATA"].eq("SEM DATA")
    if sem_data.any():
        avisos.append(
            f"{int(sem_data.sum())} linha(s) ficaram sem DATA MRP e sem DATA CLIENTE; "
            "a DATA MRP foi exibida como NI e a SEMANA DE NECESSIDADE foi posicionada na semana atual."
        )

    sem_cm = agrupado["_OP_PCP"].eq("") | ~agrupado["_OP_PCP"].isin(mapa022.keys())
    if sem_cm.any():
        avisos.append(f"{int(sem_cm.sum())} linha(s) não tiveram a OP identificada no FOR-022; DATA CM = NI.")

    agrupado["DATA MRP"] = agrupado["_DATA_MRP_RESOLVIDA"].map(
        lambda x: _data_exibicao(x) if not pd.isna(x) else "NI"
    )
    agrupado["DATA CM"] = agrupado["DATA CM"].map(
        lambda x: _data_exibicao(x) if not pd.isna(x) else "NI"
    )
    agrupado = agrupado[COLUNAS_SAIDA + (["Valor referência"] if tem_valor_referencia else [])]

    for col in ["Última solicitação", "Data de separação", "Data de conferência"]:
        agrupado[col] = agrupado[col].map(_data_exibicao)

    validacoes = []
    for cod, grupo in agrupado.groupby("COD_MRP", sort=False):
        validacoes.append(
            {
                "COD_MRP": cod,
                "Projeto válido": bool(re.fullmatch(r"\d{11}", str(grupo.iloc[0]["Projeto"]))),
                "Código válido": bool(re.fullmatch(r"\d{8}", str(grupo.iloc[0]["Código"]))),
                "Pendência recalculada": True,
                "Semana atribuída": bool(re.fullmatch(r"\d{4}-\d{2}", str(grupo.iloc[0]["SEMANA DE NECESSIDADE"]))),
            }
        )
    validacao = pd.DataFrame(validacoes)

    invalidos = int((~validacao["Projeto válido"]).sum()) + int((~validacao["Código válido"]).sum())
    if invalidos:
        erros.append(f"{invalidos} validação(ões) de código falharam após a conversão.")

    sem_semana = int((~validacao["Semana atribuída"]).sum())
    if sem_semana:
        erros.append(f"{sem_semana} linha(s) ficaram sem ano-semana válido após o tratamento.")

    metricas = {
        "linhas_brutas": len(bruto),
        "chaves_unicas": int(df["COD_MRP"].nunique()),
        "linhas_agrupadas": len(agrupado),
        "modo_consolidacao_pendencia": modo_pendencia,
        "op_produto_necessidade_divergente": int(len(necessidade_divergente)),
        "op_produto_multiplas_solicitacoes": ops_multiplas_solicitacoes,
        "op_produto_atendimento_acima_necessidade": int(sobre_atendimentos.sum()),
        "erros": len(erros),
        "codigos_provisorios": len(trilha_cadastros),
        "codigos_pendentes": len({item["Linha de origem"] for item in sugestoes_cadastros}),
        "linhas_em_quarentena": len(quarentena),
        "pendencia_em_quarentena": float(quarentena["Pendência"].sum()) if not quarentena.empty else 0.0,
    }

    return {
        "inconsistencias": quarentena,
        "codigos_provisorios": pd.DataFrame(trilha_cadastros),
        "sugestoes_cadastro": pd.DataFrame(sugestoes_cadastros),
        "tratado": agrupado,
        "validacao": validacao,
        "erros": erros,
        "avisos": avisos,
        "metricas": metricas,
    }
