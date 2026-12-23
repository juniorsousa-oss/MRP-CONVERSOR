from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import unicodedata
from pathlib import Path
from threading import Lock
from typing import Any

import pandas as pd
import streamlit as st

import central_data as central
from conversores.compras import processar_compras
from conversores.estoque import processar_estoque
from conversores.relatorio_geral import processar_relatorio_geral, REVISAO_VALOR_REFERENCIA
from conversores.tc_tp import processar_tc_tp
from conversores.semanas import versao_semana_operacional

ROOT = Path(__file__).parent
CONFIG_ENDERECOS = ROOT / "config" / "enderecos_nao_disponiveis.json"

PIPELINES = {
    "Relatório Geral": {
        "pipeline_key": "relatorio_geral_tratado",
        "derived_key": "relatorio_geral_tratado",
        "derived_name": "RELATÓRIO GERAL TRATADO",
        "sources": ["relatorio_geral", "for001", "for022", "cadastros"],
        "labels": {
            "relatorio_geral": "RELATÓRIO GERAL",
            "for001": "FOR001",
            "for022": "FOR022",
            "cadastros": "CADASTROS",
        },
    },
    "Saldo em Estoque": {
        "pipeline_key": "estoque_tratado",
        "derived_key": "estoque_tratado",
        "derived_name": "ESTOQUE TRATADO",
        "sources": ["analitico", "endereco"],
        "labels": {
            "analitico": "ANALÍTICO",
            "endereco": "ENDEREÇO",
        },
    },
    "Compras — S.C + P.C + Pré-nota": {
        "pipeline_key": "compras_tratado",
        "derived_key": "compras_tratado",
        "derived_name": "COMPRAS TRATADO",
        "sources": ["sc", "pc", "pre_nota"],
        "labels": {
            "sc": "S.C",
            "pc": "P.C",
            "pre_nota": "PRÉ NOTA",
        },
    },
    "MRP — TC/TP": {
        "pipeline_key": "tctp_tratado",
        "derived_key": "tctp_tratado",
        "derived_name": "TCTP TRATADO",
        "sources": ["pmp", "h001"],
        "labels": {
            "pmp": "PMP",
            "h001": "H001",
        },
    },
}


# Streamlit executa sessões simultâneas no mesmo processo. Não disparar
# duas conversões da mesma base nem publicar a mesma saída em paralelo.
_SYNC_LOCKS = {report_type: Lock() for report_type in PIPELINES}

def read_excel_safe(file_obj, **kwargs):
    try:
        return pd.read_excel(file_obj, **kwargs)
    except TypeError as exc:
        if "MultiCellRange" not in str(exc):
            raise
        try:
            file_obj.seek(0)
        except Exception:
            pass
        return pd.read_excel(file_obj, engine="calamine", **kwargs)


def _load_unavailable_addresses() -> list[str]:
    try:
        data = json.loads(CONFIG_ENDERECOS.read_text(encoding="utf-8"))
        return [
            str(value).strip()
            for value in data.get("enderecos_nao_disponiveis", [])
            if str(value).strip()
        ]
    except Exception:
        return []


def config_for(report_type: str) -> dict:
    if report_type not in PIPELINES:
        raise KeyError(f"Pipeline não configurado: {report_type}")
    return PIPELINES[report_type]


def get_state(report_type: str) -> dict:
    cfg = config_for(report_type)
    source_status, derived_meta = central.pipeline_state(
        cfg["sources"],
        cfg["derived_key"],
    )
    versions = central.source_versions(source_status, cfg["sources"])
    if report_type == "Relatório Geral":
        # Revisão 11: preserva também Valor referência (W) do Excel manual,
        # distinto de Valor mínimo encontrado (X), sem mudar as pendências.
        versions["revisao_calculo_relatorio_geral"] = REVISAO_VALOR_REFERENCIA
    if report_type == "MRP — TC/TP":
        # Revisão 3: fabricação é OP com coluna O (expedição) vazia
        # e coluna P sem reprovação/não aprovação. OPs expedidas saem da
        # oferta, independentemente de status EXEC. e as reprovadas
        # são auditadas sem compor materiais da BOM.
        versions["revisao_elegibilidade_pmp_expedicao_o_status_p"] = 3
        versions["revisao_validacao_estrutura_h001"] = 1
    if report_type == "Saldo em Estoque":
        # Revisão 3: além dos decimais, elimina posições ENDEREÇO com
        # saldo zero da base tratada, preservando o bruto auditável.
        versions["revisao_calculo_estoque"] = 3
    if report_type in {"Relatório Geral", "Compras — S.C + P.C + Pré-nota", "MRP — TC/TP"}:
        # Correção da interpretação de datas normalizadas ISO AAAA-MM-DD.
        # Força reconstrução das três bases potencialmente afetadas sem
        # exigir novo upload da fonte nem alterar documentos brutos.
        versions["revisao_interpretacao_datas"] = 2
        # Estes relatórios reenquadram datas vencidas na semana atual.
        # Uma nova semana operacional (domingo a sábado) muda a versão
        # lógica e dispara recálculo, mesmo sem nova carga das fontes.
        # O controle de versões da Central aceita somente inteiros.
        versions["semana_operacional_inicio"] = versao_semana_operacional()
    ready = central.all_sources_available(source_status, cfg["sources"])
    stale = ready and central.needs_reprocess(versions, derived_meta)
    return {
        "config": cfg,
        "sources": source_status,
        "derived": derived_meta,
        "versions": versions,
        "ready": ready,
        "stale": stale,
    }


def _download_sources(cfg: dict) -> dict[str, dict]:
    keys = list(cfg["sources"])
    files: dict[str, dict] = {}

    with ThreadPoolExecutor(max_workers=min(4, len(keys))) as executor:
        futures = {
            executor.submit(central.download_preferred_source, key): key
            for key in keys
        }
        for future in as_completed(futures):
            key = futures[future]
            files[key] = future.result()

    return files


def _source_frame(source: dict, **kwargs) -> pd.DataFrame:
    if source.get("normalized"):
        allowed = {
            "sheet_name": kwargs.get("sheet_name", 0),
            "header": kwargs.get("header", 0),
        }
        return central.source_frame(source["pack"], **allowed)

    file_obj = source["raw"]
    return read_excel_safe(file_obj, **kwargs)


def _source_sheet_names(source: dict) -> list[str]:
    if source.get("normalized"):
        return central.source_sheet_names(source["pack"])
    file_obj = source["raw"]
    excel = pd.ExcelFile(file_obj)
    names = list(excel.sheet_names)
    try:
        file_obj.seek(0)
    except Exception:
        pass
    return names


def _normalize_sheet_name(value: str) -> str:
    """Normaliza diferenças de acentos, pontuação e espaços nos nomes das abas."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def _select_pc_sheet(source: dict) -> str:
    """Identifica a aba de pedidos autorizados, sem assumir ordem no arquivo."""
    sheets = _source_sheet_names(source)
    if not sheets:
        raise ValueError("O arquivo P.C. não contém planilhas disponíveis.")

    original = "2-Pedido de Compras   Autoriz"
    desired = _normalize_sheet_name(original)
    exact = [name for name in sheets if _normalize_sheet_name(name) == desired]
    if len(exact) == 1:
        chosen = exact[0]
    else:
        # O relatório ERP pode alterar a quantidade de espaços ou abreviar o título.
        named = [
            name for name in sheets
            if (
                "pedido de compras" in _normalize_sheet_name(name)
                and "autor" in _normalize_sheet_name(name)
                and "nao autor" not in _normalize_sheet_name(name)
            )
        ]
        if len(named) == 1:
            chosen = named[0]
        else:
            # Última alternativa: somente uma aba com a estrutura esperada do P.C.
            # A coluna V é o Centro de Custo no modelo existente.
            structured = []
            for name in sheets:
                try:
                    probe = _source_frame(source, sheet_name=name, header=1)
                    if probe.shape[1] < 22:
                        continue
                    cc = (
                        probe.iloc[:500, 21]
                        .astype("string").fillna("").str.strip()
                        .str.replace(r"\.0$", "", regex=True)
                    )
                    if cc.eq("600307").any():
                        structured.append(name)
                except (ValueError, IndexError, TypeError):
                    continue
            if len(structured) != 1:
                raise ValueError(
                    "Não foi possível identificar com segurança a aba de "
                    "pedidos de compras autorizados no P.C. "
                    f"Abas disponíveis: {sheets}. "
                    "Verifique o modelo exportado pelo Protheus."
                )
            chosen = structured[0]

    frame = _source_frame(source, sheet_name=chosen, header=1)
    if frame.shape[1] < 22:
        raise ValueError(
            f"A aba '{chosen}' do P.C. possui {frame.shape[1]} colunas; "
            "são necessárias pelo menos 22 (até a coluna V - Centro de Custo)."
        )
    return chosen


def _incorporar_quarentena_mes(result: dict, source: dict) -> dict:
    """Incorpora a aba opcional de erros MES à quarentena persistente MRP.

    O arquivo Geral contém SOMENTE registros aprovados na ingestão.
    Não recuperamos códigos automaticamente para os itens rejeitados.
    O relatório Excel manual legado (sem aba adicional) não muda.
    """
    abas = _source_sheet_names(source)
    sheet = next((x for x in abas if x.casefold() == "inconsistencias mes"), None)
    if sheet is None:
        return result
    raw = _source_frame(source, sheet_name=sheet)
    required = {
        "Linha JSON", "Projeto informado", "Código informado", "Descrição",
        "Qtd. necessária informada", "Qtd. atendida informada",
        "Motivo", "Status",
    }
    if not required.issubset(set(raw.columns)):
        raise ValueError("Aba Inconsistencias MES incompleta; fonte não será publicada.")
    if raw.empty:
        return result
    original = result.get("inconsistencias")
    if not isinstance(original, pd.DataFrame):
        raise ValueError("Relatório Geral sem estrutura de inconsistências.")

    # Conservar as informações originais, sem atribuir identificador fictício.
    sidecar = pd.DataFrame({
        "Linha de origem": raw["Linha JSON"],
        "Projeto informado": raw["Projeto informado"],
        "Código informado": raw["Código informado"],
        "Descrição": raw["Descrição"],
        "Qtd. necessária": raw["Qtd. necessária informada"],
        "Qtd. atendida": raw["Qtd. atendida informada"],
        "Última solicitação": "",
        "Motivo": raw["Motivo"],
        "Status": "PENDENTE DE REGULARIZAÇÃO",
        "ORIGEM DO CÓDIGO": "MES (API · QUARENTENA)",
        "DESCRIÇÃO REFERÊNCIA CADASTROS": "",
    })
    necessidade = pd.to_numeric(sidecar["Qtd. necessária"], errors="coerce")
    atendida = pd.to_numeric(sidecar["Qtd. atendida"], errors="coerce")
    sidecar["Pendência"] = (necessidade - atendida).where(
        necessidade.notna() & atendida.notna()
    )
    # A publicação da quarentena antecede a base principal no pipeline atual.
    result = dict(result)
    result["inconsistencias"] = pd.concat(
        [original, sidecar],
        ignore_index=True,
        sort=False,
    )
    result.setdefault("avisos", []).append(
        f"MES API: {len(sidecar)} registro(s) isolado(s) para correção; "
        "os materiais válidos continuam sendo processados."
    )
    return result


def _process(report_type: str, files: dict[str, dict]) -> dict:
    if report_type == "Relatório Geral":
        bruto = _source_frame(files["relatorio_geral"], sheet_name="Geral")
        for001 = _source_frame(files["for001"], sheet_name="PAINEL", header=4)
        for022 = _source_frame(files["for022"], sheet_name="Datas esperadas", header=0)
        cadastros = _source_frame(files["cadastros"], header=1)
        resultado = processar_relatorio_geral(bruto, for001, for022, cadastros=cadastros)
        tratado = resultado.get("tratado")
        header_w = "Valor referência" in [str(c).strip() for c in bruto.columns]
        ref_saida = isinstance(tratado, pd.DataFrame) and "Valor referência" in tratado.columns
        print(f"[GERAL W] revisão={REVISAO_VALOR_REFERENCIA} entrada={header_w} "
              f"saída={ref_saida} positivos={int(tratado['Valor referência'].gt(0).sum()) if ref_saida else 0}", flush=True)
        if header_w and not ref_saida and not resultado.get("erros"):
            raise RuntimeError("Coluna Valor referência está na origem e não foi preservada. Base anterior protegida.")
        return _incorporar_quarentena_mes(resultado, files["relatorio_geral"])

    if report_type == "Saldo em Estoque":
        analitico = _source_frame(files["analitico"], header=1)
        endereco = _source_frame(files["endereco"], header=1)
        return processar_estoque(
            analitico,
            endereco,
            _load_unavailable_addresses(),
        )

    if report_type == "Compras — S.C + P.C + Pré-nota":
        sc = _source_frame(files["sc"], header=1)

        pc_source = files["pc"]
        sheet = _select_pc_sheet(pc_source)
        pc = _source_frame(pc_source, sheet_name=sheet, header=1)
        pre_nota = _source_frame(files["pre_nota"], header=1)
        return processar_compras(sc, pc, pre_nota)

    if report_type == "MRP — TC/TP":
        pmp = _source_frame(files["pmp"])
        h001 = _source_frame(files["h001"])
        try:
            return processar_tc_tp(pmp, h001)
        except ValueError as exc:
            raise ValueError(f"TC/TP — confira as fontes PMP e H001: {exc}") from exc

    raise KeyError(report_type)


def sync_pipeline(report_type: str, force: bool = False) -> dict:
    config_for(report_type)
    lock = _SYNC_LOCKS[report_type]
    if not lock.acquire(blocking=False):
        state = get_state(report_type)
        return {**state, "sync_status": "PROCESSANDO", "result": None}
    try:
        # Releia os recibos após adquirir o lock, para não reusar versão antiga.
        return _sync_pipeline_locked(report_type, force)
    finally:
        lock.release()


def _sync_pipeline_locked(report_type: str, force: bool) -> dict:
    state = get_state(report_type)
    cfg = state["config"]

    if not state["ready"]:
        return {**state, "sync_status": "AGUARDANDO", "result": None}

    if not force and not state["stale"]:
        return {**state, "sync_status": "ATUALIZADO", "result": None}

    run_id = central.pipeline_start(cfg["pipeline_key"], state["versions"])

    try:
        files = _download_sources(cfg)
        result = _process(report_type, files)
        errors = list(result.get("erros") or [])

        if errors:
            central.pipeline_finish(
                run_id,
                "ERRO",
                rows_count=int(
                    len(result.get("tratado"))
                    if isinstance(result.get("tratado"), pd.DataFrame)
                    else 0
                ),
                message=" | ".join(str(item) for item in errors[:10]),
            )
            return {
                **state,
                "sync_status": "ERRO",
                "result": result,
                "error": " | ".join(str(item) for item in errors[:10]),
            }

        treated = result.get("tratado")
        if not isinstance(treated, pd.DataFrame):
            raise RuntimeError("O conversor não retornou uma base tratada válida.")

        # Quarentena persistente: os itens sem chave válida continuam
        # acessíveis para conferência, sem contaminar a demanda do MRP.
        quarantined = pd.DataFrame()
        if report_type == "Relatório Geral":
            quarantined = result.get("inconsistencias")
            if not isinstance(quarantined, pd.DataFrame):
                raise RuntimeError("Relatório Geral sem diagnóstico de inconsistências.")
            central.publish_derived(
                "relatorio_geral_inconsistencias",
                quarantined,
                state["versions"],
            )

        published = central.publish_derived(
            cfg["derived_key"],
            treated,
            state["versions"],
        )
        has_warnings = not quarantined.empty
        warning_message = ""
        if has_warnings:
            pending_total = float(quarantined["Pendência"].sum())
            warning_message = (
                f"CONCLUÍDO COM RESSALVAS: {len(quarantined)} registro(s) "
                f"em quarentena com {pending_total:g} unidade(s) pendente(s); "
                "base principal publicada apenas com materiais válidos. "
                "Consulte INCONSISTÊNCIAS DO RELATÓRIO GERAL."
            )
        central.pipeline_finish(
            run_id,
            "CONCLUÍDO_COM_RESSALVAS" if has_warnings else "CONCLUÍDO",
            rows_count=len(treated),
            message=warning_message,
        )

        refreshed = {
            **state,
            "derived": {
                **published,
                "available": True,
            },
            "stale": False,
        }
        return {
            **refreshed,
            "sync_status": "PROCESSADO_COM_RESSALVAS" if has_warnings else "PROCESSADO",
            "result": result,
            "published": published,
        }
    except Exception as exc:
        error_text = str(exc)
        if "aguardando normalização" in error_text.lower():
            central.pipeline_finish(
                run_id,
                "AGUARDANDO",
                message=error_text,
            )
            return {
                **state,
                "sync_status": "AGUARDANDO",
                "result": None,
                "error": error_text,
            }

        central.pipeline_finish(
            run_id,
            "ERRO",
            message=f"{type(exc).__name__}: {exc}",
        )
        return {
            **state,
            "sync_status": "ERRO",
            "result": None,
            "error": error_text,
        }


@st.cache_data(show_spinner=False, ttl=3600)
def _cached_current_frame(
    base_key: str,
    processed_at: str,
    source_versions_token: str,
) -> tuple[pd.DataFrame | None, dict]:
    try:
        return central.download_derived(base_key)
    except Exception:
        return None, {}


def current_frame(
    report_type: str,
    derived_meta: dict | None = None,
) -> tuple[pd.DataFrame | None, dict]:
    cfg = config_for(report_type)
    meta = derived_meta or {}

    processed_at = str(meta.get("processed_at") or "")
    versions = meta.get("source_versions") or {}
    token = json.dumps(
        versions,
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )

    if not processed_at and not token:
        try:
            status = central.derived_status([cfg["derived_key"]])
            meta = status.get(cfg["derived_key"]) or {}
            processed_at = str(meta.get("processed_at") or "")
            versions = meta.get("source_versions") or {}
            token = json.dumps(
                versions,
                sort_keys=True,
                ensure_ascii=False,
                default=str,
            )
        except Exception:
            return None, {}

    return _cached_current_frame(
        cfg["derived_key"],
        processed_at,
        token,
    )


@st.cache_data(show_spinner=False, ttl=90)
def _cached_inconsistencias_frame(processed_at: str, source_versions_token: str) -> pd.DataFrame:
    frame, _ = central.download_derived("relatorio_geral_inconsistencias")
    return frame


def inconsistencias_relatorio_geral() -> pd.DataFrame:
    """Consulta a quarentena persistente da base atual, não erros da sessão."""
    status = central.derived_status(["relatorio_geral_inconsistencias"])
    meta = status.get("relatorio_geral_inconsistencias") or {}
    if not meta.get("available"):
        return pd.DataFrame()
    processed_at = str(meta.get("processed_at") or "")
    token = json.dumps(meta.get("source_versions") or {}, sort_keys=True)
    return _cached_inconsistencias_frame(processed_at, token)


def clear_current_frame_cache() -> None:
    _cached_current_frame.clear()
    _cached_inconsistencias_frame.clear()


def _compact_state(state: dict) -> dict:
    return {
        "sync_status": str(state.get("sync_status") or ""),
        "error": str(state.get("error") or ""),
        "sources": state.get("sources") or {},
        "derived": state.get("derived") or {},
        "versions": state.get("versions") or {},
        "stale": bool(state.get("stale")),
        "ready": bool(state.get("ready")),
    }


def inspect_all_pipelines() -> dict[str, dict]:
    """Fotografia leve dos quatro pipelines, sem baixar bases tratadas."""
    results: dict[str, dict] = {}
    for report_type in PIPELINES:
        try:
            state = get_state(report_type)
            state["sync_status"] = (
                "ATUALIZADO"
                if state.get("ready") and not state.get("stale")
                else "AGUARDANDO"
            )
            results[report_type] = _compact_state(state)
        except Exception as exc:
            results[report_type] = {
                "sync_status": "ERRO",
                "error": str(exc),
                "sources": {},
                "derived": {},
                "versions": {},
                "stale": False,
                "ready": False,
            }
    return results


def sync_all_pipelines(force: bool = False) -> dict[str, dict]:
    results: dict[str, dict] = {}
    for report_type in PIPELINES:
        sync = sync_pipeline(report_type, force=force)
        results[report_type] = _compact_state(sync)
    return results


def warm_all_current_frames(results: dict[str, dict] | None = None) -> dict[str, int]:
    warmed: dict[str, int] = {}
    for report_type in PIPELINES:
        try:
            meta = ((results or {}).get(report_type) or {}).get("derived") or {}
            frame, _ = current_frame(report_type, derived_meta=meta)
            warmed[report_type] = int(len(frame)) if isinstance(frame, pd.DataFrame) else 0
        except Exception:
            warmed[report_type] = 0
    return warmed


def source_label(report_type: str, source_key: str) -> str:
    cfg = config_for(report_type)
    return str((cfg.get("labels") or {}).get(source_key) or source_key.upper())
