import pandas as pd
import unittest

from conversores.tc_tp import processar_tc_tp
from test_tctp_pmp_expedicao import pmp, h001


class EstruturaH001(unittest.TestCase):
    def test_rejeita_pmp_mesmo_com_colunas_suficientes(self):
        errado = pd.DataFrame([[0] * 27], columns=[f"coluna_{i}" for i in range(27)])
        with self.assertRaisesRegex(ValueError, "MATERIAL|PRODUTO"):
            processar_tc_tp(pd.DataFrame([pmp("26-1120-01", "PROGRAMADO")]), errado)


    def test_bloqueia_quando_nenhuma_op_tem_componente(self):
        dados = pd.DataFrame([pmp("26-1120-01", "PROGRAMADO", produto="99999999")])
        saida = processar_tc_tp(dados, h001())
        assert any("nenhum componente válido" in erro for erro in saida["erros"])
        assert saida["tratado"]["MATERIAL"].tolist() == ["00000000"]


    def test_op_vinculada_explode_e_op_sem_bom_fica_auditavel(self):
        dados = pd.DataFrame([
            pmp("26-1120-01", "PROGRAMADO"),
            pmp("26-1120-02", "PROGRAMADO"),
            pmp("26-1120-03", "PROGRAMADO", produto="99999999"),
        ])
        saida = processar_tc_tp(dados, h001())
        assert not saida["erros"]
        assert saida["tratado"]["QUANTIDADE POR OF"].sum() == 4
        assert saida["validacao"]["TIPO"].eq("BOM NÃO ENCONTRADA").any()

    def test_pipeline_nao_publica_quando_pmp_nao_vincula_ao_h001(self):
        from unittest.mock import patch
        from pipeline_sync import _sync_pipeline_locked, config_for
        import pipeline_sync

        nome = "MRP — TC/TP"
        dados = pd.DataFrame([pmp("26-1120-01", "PROGRAMADO", produto="99999999")])
        resultado = processar_tc_tp(dados, h001())
        estado = {
            "config": config_for(nome), "ready": True, "stale": True,
            "versions": {"pmp": 179, "h001": 7},
        }
        with patch.object(pipeline_sync, "get_state", return_value=estado), \
             patch.object(pipeline_sync, "_download_sources", return_value={}), \
             patch.object(pipeline_sync, "_process", return_value=resultado), \
             patch.object(pipeline_sync.central, "pipeline_start", return_value="run"), \
             patch.object(pipeline_sync.central, "pipeline_finish") as finish, \
             patch.object(pipeline_sync.central, "publish_derived") as publish:
            self.assertEqual(_sync_pipeline_locked(nome, False)["sync_status"], "ERRO")
            publish.assert_not_called()
            self.assertEqual(finish.call_args.args[:2], ("run", "ERRO"))
