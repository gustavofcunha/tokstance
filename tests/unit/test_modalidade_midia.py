"""Testes unitarios e de integracao para perguntas de modalidade (P2), forma de expressao (P3), revisao recolhida e dashboard admin."""

from pathlib import Path
import sqlite3
import time

import gradio as gr
import pandas as pd
import pytest

from tokstance.backend.domain.models import (
    OPCOES_FORMA_EXPRESSAO,
    OPCOES_MODALIDADE_MIDIA,
    OPCOES_TAREFA_PADRAO,
    PERGUNTA_FORMA_EXPRESSAO,
    PERGUNTA_MODALIDADE_MIDIA,
    deve_pular_pergunta_modalidade,
    gerar_combinacoes_rotulos,
    limpar_opcoes_linhas,
    obter_perguntas_adicionais_padrao,
)
from tokstance.backend.domain.replacements import ler_resultados
from tokstance.backend.repositories.database import BancoDadosSQLite
from tokstance.backend.repositories.study_repo import RepositorioEstudo
from tokstance.backend.repositories.user_repo import RepositorioUsuarios
from tokstance.backend.security.validators import validar_opcoes_tarefa
from tokstance.backend.services.admin_service import ServicoAdministracao
from tokstance.backend.services.auth_service import ServicoAutenticacao
from tokstance.backend.services.queue_service import ServicoFilaAnotacao
from tokstance.frontend.components import (
    agreement_summary,
    generate_progress_bar,
    renderizar_analise_modalidade_expressao_html,
    renderizar_revisao_etapas_html,
)
from tokstance.frontend.gradio_ui import construir_interface, gerar_tabela_penalidades_df
from tokstance.frontend.theme import APP_CSS


def _criar_pool_videos() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "id": f"mod_vid_{i}",
                "url": f"https://www.tiktok.com/@canal/video/9000{i}",
                "target": "Tema Teste",
                "video_description": f"Descricao {i}",
                "voice_to_text": f"Transcricao {i}",
                "video_duration": "20.0",
            }
            for i in range(1, 5)
        ]
    )


def _extrair_handlers(app: gr.Blocks) -> dict:
    handlers = {}
    for dep in app.fns.values():
        fn = dep.fn
        if fn is not None and hasattr(fn, "__name__"):
            handlers[fn.__name__] = fn
    return handlers


@pytest.mark.unit
@pytest.mark.parametrize(
    "posicao,esperado",
    [
        ("Não sei", True),
        ("não sei", True),
        ("NAO SEI", True),
        ("Não Sei", True),
        ("Vídeo não carregou", True),
        ("video nao carregou", True),
        ("O vídeo não carregou", True),
        ("Contra", False),
        ("A Favor", False),
        ("Neutro", False),
        ("Vídeo não relacionado ao target", False),
        ("", False),
        (None, False),
    ],
)
def test_deve_pular_pergunta_modalidade_regras(posicao, esperado: bool) -> None:
    assert deve_pular_pergunta_modalidade(posicao) is esperado


@pytest.mark.unit
def test_persistencia_modalidade_e_forma_expressao_sqlite_diario_e_csv(tmp_path: Path) -> None:
    banco = BancoDadosSQLite(tmp_path / "modalidade.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("pesq_mod", "SenhaForte123", email="pesq@ufmg.br")
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=3,
        numero_vagas=1,
        codigo_convite="TOK-MOD01",
        permitir_admin_como_rotulador=True,
    )
    t_id = int(tarefa["tarefa_id"])
    estado = fila.aceitar_aviso_conteudo_sensivel(t_id, "pesq_mod")
    aid_1 = estado["video_atual"]["assignment_id"]

    # Salva com modalidade e forma de expressao validas
    res = fila.salvar_anotacao_e_avancar(
        tarefa_id=t_id,
        nome_usuario="pesq_mod",
        assignment_id=aid_1,
        posicao="A Favor",
        tempo_analise_segundos=18.5,
        modalidade_influente="Texto na tela do vídeo",
        forma_expressao="Irônico, sarcástico ou humorístico",
    )
    assert res["anotacao_salva"]["stance"] == "A Favor"
    assert res["anotacao_salva"]["modalidade_influente"] == "Texto na tela do vídeo"
    assert res["anotacao_salva"]["forma_expressao"] == "Irônico, sarcástico ou humorístico"

    # Valida rejeicao de modalidade e forma de expressao invalidas
    aid_2 = res["estado_fila"]["video_atual"]["assignment_id"]
    with pytest.raises(ValueError, match="não pertence às opções válidas"):
        fila.salvar_anotacao_e_avancar(
            tarefa_id=t_id,
            nome_usuario="pesq_mod",
            assignment_id=aid_2,
            posicao="Contra",
            tempo_analise_segundos=12.0,
            modalidade_influente="Opcao Invalida",
        )

    with pytest.raises(ValueError, match="não pertence às opções válidas"):
        fila.salvar_anotacao_e_avancar(
            tarefa_id=t_id,
            nome_usuario="pesq_mod",
            assignment_id=aid_2,
            posicao="Contra",
            tempo_analise_segundos=12.0,
            modalidade_influente="Elementos visuais",
            forma_expressao="Expressao Invalida",
        )

    # Exporta CSV e verifica colunas modalidade_influente e forma_expressao
    caminhos = admin.exportar_arquivos_console(t_id, diretorio_destino=tmp_path / "exports")
    df_csv = pd.read_csv(caminhos.arquivo_resultados, dtype=str).fillna("")
    assert "modalidade_influente" in df_csv.columns
    assert "forma_expressao" in df_csv.columns
    assert df_csv.loc[0, "stance"] == "A Favor"
    assert df_csv.loc[0, "modalidade_influente"] == "Texto na tela do vídeo"
    assert df_csv.loc[0, "forma_expressao"] == "Irônico, sarcástico ou humorístico"

    # Verifica leitura via ler_resultados (incluindo retrocompatibilidade com CSV legado sem as novas colunas)
    df_lido = ler_resultados(caminhos.arquivo_resultados)
    assert df_lido.loc[0, "modalidade_influente"] == "Texto na tela do vídeo"
    assert df_lido.loc[0, "forma_expressao"] == "Irônico, sarcástico ou humorístico"

    csv_legado = tmp_path / "legado.csv"
    df_csv.drop(columns=["modalidade_influente", "forma_expressao"]).to_csv(csv_legado, index=False)
    df_legado_lido = ler_resultados(csv_legado)
    assert "modalidade_influente" in df_legado_lido.columns
    assert "forma_expressao" in df_legado_lido.columns
    assert df_legado_lido.loc[0, "modalidade_influente"] == ""
    assert df_legado_lido.loc[0, "forma_expressao"] == ""

    # Verifica preservacao no diario e reconstrucao do banco
    consolidado = banco.diario_anotacoes.ler_registros_consolidados()
    chave = f"{t_id}:{aid_1}"
    assert consolidado[chave]["modalidade_influente"] == "Texto na tela do vídeo"
    assert consolidado[chave]["forma_expressao"] == "Irônico, sarcástico ou humorístico"

    banco.executar("DELETE FROM anotacoes WHERE tarefa_id = ?;", (t_id,))
    assert repo_e.carregar_anotacoes_tarefa_df(t_id).empty
    reconstruidos = banco.diario_anotacoes.reconstruir_banco(banco, tarefa_id=t_id)
    assert reconstruidos == 1
    df_apos = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert df_apos.loc[0, "modalidade_influente"] == "Texto na tela do vídeo"
    assert df_apos.loc[0, "forma_expressao"] == "Irônico, sarcástico ou humorístico"


@pytest.mark.unit
def test_migracao_incremental_banco_legado_sem_colunas_novas(tmp_path: Path) -> None:
    db_path = tmp_path / "legado.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE anotacoes (
            anotacao_id INTEGER PRIMARY KEY AUTOINCREMENT,
            tarefa_id INTEGER NOT NULL,
            assignment_id TEXT NOT NULL,
            usuario_id INTEGER,
            labeler TEXT NOT NULL,
            video_id TEXT NOT NULL,
            url TEXT NOT NULL,
            target TEXT NOT NULL,
            stance TEXT NOT NULL,
            tempo_analise_segundos REAL NOT NULL DEFAULT 0.0,
            video_duration TEXT NOT NULL DEFAULT '',
            timestamp TEXT NOT NULL,
            UNIQUE(tarefa_id, assignment_id)
        );
        """
    )
    conn.execute(
        """
        INSERT INTO anotacoes (
            tarefa_id, assignment_id, usuario_id, labeler, video_id,
            url, target, stance, tempo_analise_segundos, video_duration, timestamp
        )
        VALUES (1, 'ASG-LEG', NULL, 'rot1', 'v1', 'https://t/1', 'Alvo', 'Contra', 15.0, '20.0', '2026-11-01 10:00:00');
        """
    )
    conn.commit()
    conn.close()

    banco = BancoDadosSQLite(db_path)
    cols = [r["name"] for r in banco.consultar_todos("PRAGMA table_info(anotacoes);")]
    assert "modalidade_influente" in cols
    assert "forma_expressao" in cols
    linha = banco.consultar_um(
        "SELECT stance, modalidade_influente, forma_expressao FROM anotacoes WHERE assignment_id = 'ASG-LEG';"
    )
    assert linha is not None
    assert linha["stance"] == "Contra"
    assert linha["modalidade_influente"] == ""
    assert linha["forma_expressao"] == ""


@pytest.mark.unit
def test_ui_fluxo_tres_etapas_revisao_recolhida_e_edicao_inline(tmp_path: Path) -> None:
    banco = BancoDadosSQLite(tmp_path / "ui_mod.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("rot_ui_mod", "SenhaForte123", email="rot_ui@ufmg.br")
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=3,
        numero_vagas=1,
        opcoes_posicao=["Contra", "A Favor", "Neutro", "Não sei", "Vídeo não carregou"],
        codigo_convite="TOK-UIMOD1",
        permitir_admin_como_rotulador=True,
    )
    t_id = int(tarefa["tarefa_id"])

    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    h = _extrair_handlers(app)

    sessao_base = {
        "usuario_id": u["usuario_id"],
        "nome_usuario": "rot_ui_mod",
        "nome_completo": "ROT UI",
        "login_time": time.time(),
    }
    res_abrir = h["processar_acao_hub"](f"rotular:{t_id}", sessao_base)
    sessao = res_abrir[-1]
    assert sessao["etapa_anotacao"] == "posicao"
    aid_v1 = sessao["assignment_id"]

    # Etapa 1 -> seleciona "A Favor" e avanca para Etapa 2 (modalidade) com Etapa 1 recolhida acima
    res_s1 = h["salvar_resposta_rotulador"]("A Favor", sessao)
    (
        _vid_u, perg_s2, _pb_u, radio_s2, _toast, _ctrl, erro_s2,
        rev_antes_s2, rev_depois_s2, sessao_s2,
    ) = res_s1
    assert PERGUNTA_MODALIDADE_MIDIA in perg_s2
    assert "Pergunta 2/3" in perg_s2
    assert [c[0] if isinstance(c, tuple) else c for c in radio_s2["choices"]] == list(OPCOES_MODALIDADE_MIDIA)
    assert "A Favor" in rev_antes_s2
    assert "tokstanceEditarEtapa('posicao')" in rev_antes_s2
    assert rev_depois_s2 == ""
    assert erro_s2["visible"] is False
    assert sessao_s2["etapa_anotacao"] == "modalidade"
    assert repo_e.carregar_anotacoes_tarefa_df(t_id).empty

    # Etapa 2 sem selecao exibe aviso
    res_vazia_mod = h["salvar_resposta_rotulador"]("", sessao_s2)
    assert "modalidade de mídia" in res_vazia_mod[4].lower()

    # Etapa 2 -> seleciona modalidade e avanca para Etapa 3 (forma de expressao) com Etapa 1 e 2 recolhidas acima
    res_s2 = h["salvar_resposta_rotulador"]("Áudio/transcrição do vídeo", sessao_s2)
    (
        _vid_u, perg_s3, _pb_u, radio_s3, _toast, _ctrl, erro_s3,
        rev_antes_s3, rev_depois_s3, sessao_s3,
    ) = res_s2
    assert PERGUNTA_FORMA_EXPRESSAO in perg_s3
    assert "Pergunta 3/3" in perg_s3
    opcoes_p3_visiveis = [c[0] if isinstance(c, tuple) else c for c in radio_s3["choices"]]
    assert opcoes_p3_visiveis == [
        o for o in OPCOES_FORMA_EXPRESSAO if o != "Vídeo não relacionado ao target"
    ]
    assert "Vídeo não relacionado ao target" not in opcoes_p3_visiveis
    assert "A Favor" in rev_antes_s3
    assert "Áudio/transcrição do vídeo" in rev_antes_s3
    assert "tokstanceEditarEtapa('posicao')" in rev_antes_s3
    assert "tokstanceEditarEtapa('modalidade')" in rev_antes_s3
    assert rev_depois_s3 == ""
    assert sessao_s3["etapa_anotacao"] == "expressao"
    assert repo_e.carregar_anotacoes_tarefa_df(t_id).empty

    # Clica em "Alterar" na Pergunta 1 estando na Pergunta 3 (com rascunho na P3):
    # Pergunta 1 expande com "A Favor", enquanto Pergunta 2 e 3 encolhem abaixo!
    res_edit_p1 = h["editar_etapa_rotulador"]("posicao:123", "Implícito e indireto", sessao_s3)
    rev_antes_e1, perg_e1, radio_e1, rev_depois_e1, erro_e1, sessao_e1 = res_edit_p1
    assert rev_antes_e1 == ""
    assert "Pergunta 1/3" in perg_e1
    assert radio_e1["value"] == "A Favor"
    assert "Áudio/transcrição do vídeo" in rev_depois_e1
    assert "Implícito e indireto" in rev_depois_e1
    assert erro_e1["visible"] is True
    assert sessao_e1["etapa_anotacao"] == "posicao"

    # Altera P1 para "Contra" e avanca -> P2 expande ja pre-selecionada e P3 continua recolhida abaixo
    res_p1_alterada = h["salvar_resposta_rotulador"]("Contra", sessao_e1)
    assert res_p1_alterada[3]["value"] == "Áudio/transcrição do vídeo"
    assert "Contra" in res_p1_alterada[7]
    assert "Implícito e indireto" in res_p1_alterada[8]

    # Confirma P2 -> P3 expande ja pre-selecionada com "Implícito e indireto"
    res_p2_conf = h["salvar_resposta_rotulador"]("Elementos visuais", res_p1_alterada[-1])
    assert res_p2_conf[3]["value"] == "Implícito e indireto"
    assert "Contra" in res_p2_conf[7]
    assert "Elementos visuais" in res_p2_conf[7]

    # Tenta salvar P3 sem selecao -> aviso
    res_vazia_exp = h["salvar_resposta_rotulador"]("", res_p2_conf[-1])
    assert "posicionamento é expresso" in res_vazia_exp[4].lower()

    # Finaliza P3 -> salva no SQLite, dispara animacao de transicao + toast e avanca para o video 2
    res_final = h["salvar_resposta_rotulador"]("Irônico, sarcástico ou humorístico", res_p2_conf[-1])
    sessao_v2 = res_final[-1]
    assert sessao_v2["etapa_anotacao"] == "posicao"
    assert sessao_v2["assignment_id"] != aid_v1
    assert "video-card-enter" in str(res_final[0])
    assert "progress-new-video-pill" not in str(res_final[2])
    assert "resposta salva com sucesso." in str(res_final[4]).lower()
    assert res_final[7] == ""
    assert res_final[8] == ""
    assert res_final[6]["visible"] is True

    df_anot = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert len(df_anot) == 1
    assert df_anot.loc[0, "stance"] == "Contra"
    assert df_anot.loc[0, "modalidade_influente"] == "Elementos visuais"
    assert df_anot.loc[0, "forma_expressao"] == "Irônico, sarcástico ou humorístico"


@pytest.mark.unit
def test_ui_pula_modalidade_e_expressao_para_nao_sei_video_nao_carregou_e_botao_erro(tmp_path: Path) -> None:
    banco = BancoDadosSQLite(tmp_path / "ui_skip.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("rot_skip", "SenhaForte123", email="rot_skip@ufmg.br")
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=3,
        numero_vagas=1,
        opcoes_posicao=["Contra", "A Favor", "Não sei", "Vídeo não carregou"],
        codigo_convite="TOK-SKIP01",
        permitir_admin_como_rotulador=True,
    )
    t_id = int(tarefa["tarefa_id"])

    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    h = _extrair_handlers(app)

    sessao_base = {
        "usuario_id": u["usuario_id"],
        "nome_usuario": "rot_skip",
        "nome_completo": "ROT SKIP",
        "login_time": time.time(),
    }
    sessao = h["processar_acao_hub"](f"rotular:{t_id}", sessao_base)[-1]
    aid_1 = sessao["assignment_id"]

    # 1. "Não sei" pula P2 e P3 e salva imediatamente
    res_nao_sei = h["salvar_resposta_rotulador"]("Não sei", sessao)
    sessao_2 = res_nao_sei[-1]
    assert sessao_2["etapa_anotacao"] == "posicao"
    assert sessao_2["assignment_id"] != aid_1
    assert PERGUNTA_MODALIDADE_MIDIA not in str(res_nao_sei[1])
    assert PERGUNTA_FORMA_EXPRESSAO not in str(res_nao_sei[1])

    # 2. "Vídeo não carregou" pula P2 e P3 e salva imediatamente
    aid_2 = sessao_2["assignment_id"]
    res_nao_carregou = h["salvar_resposta_rotulador"]("Vídeo não carregou", sessao_2)
    sessao_3 = res_nao_carregou[-1]
    assert sessao_3["etapa_anotacao"] == "posicao"
    assert sessao_3["assignment_id"] != aid_2

    df_anot = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert len(df_anot) == 2
    assert df_anot.loc[0, "stance"] == "Não sei"
    assert df_anot.loc[0, "modalidade_influente"] == ""
    assert df_anot.loc[0, "forma_expressao"] == ""
    assert df_anot.loc[1, "stance"] == "Vídeo não carregou"
    assert df_anot.loc[1, "modalidade_influente"] == ""
    assert df_anot.loc[1, "forma_expressao"] == ""

    # 3. Botao "O vídeo não carregou" tambem nao dispara P2 nem P3
    sessao_3["start_time"] = time.time() - 15.0
    res_btn_erro = h["reportar_erro_rotulador"](sessao_3)
    assert res_btn_erro[-1]["etapa_anotacao"] == "posicao"
    assert res_btn_erro[7] == ""
    assert res_btn_erro[8] == ""


@pytest.mark.unit
def test_dashboard_admin_renderiza_visualizacoes_modalidade_e_forma_expressao() -> None:
    resultados_df = pd.DataFrame(
        [
            {
                "timestamp": "2026-12-16 10:00:00",
                "labeler": "rot1",
                "video_id": "v1",
                "url": "https://www.tiktok.com/@u/video/1",
                "target": "Clima",
                "stance": "A Favor",
                "tempo_analise_segundos": 14.0,
                "video_duration": "20.0",
                "assignment_id": "a1",
                "modalidade_influente": "Texto na tela do vídeo",
                "forma_expressao": "Explícito e direto",
            },
            {
                "timestamp": "2026-12-16 10:02:00",
                "labeler": "rot2",
                "video_id": "v1",
                "url": "https://www.tiktok.com/@u/video/1",
                "target": "Clima",
                "stance": "Contra",
                "tempo_analise_segundos": 28.0,
                "video_duration": "20.0",
                "assignment_id": "a2",
                "modalidade_influente": "Áudio/transcrição do vídeo",
                "forma_expressao": "Irônico, sarcástico ou humorístico",
            },
        ]
    )
    html_secao = renderizar_analise_modalidade_expressao_html(resultados_df)
    assert "Modalidade de mídia que mais influenciou" in html_secao
    assert "Como o posicionamento é expresso" in html_secao
    assert "Modalidade Influente × Forma de Expressão" in html_secao
    assert "Tempo mediano por forma de expressão" in html_secao
    assert "Texto na tela do vídeo" in html_secao
    assert "Irônico, sarcástico ou humorístico" in html_secao
    assert OPCOES_FORMA_EXPRESSAO == (
        "Explícito e direto",
        "Implícito e indireto",
        "Irônico, sarcástico ou humorístico",
        "Vídeo neutro ou sem posicionamento claro",
        "Vídeo não relacionado ao target",
    )
    assert "Vídeo neutro ou sem posicionamento claro" in html_secao
    assert "Vídeo não relacionado ao target" in html_secao

    # Verifica integracao no dashboard completo + micro-tags na tabela de discordancias
    html_dash = agreement_summary(
        agreement_data={
            "alfa": 0.1,
            "videos_com_multiplas_anotacoes": 1,
            "anotacoes_consideradas": 2,
            "videos_com_discordancia": [
                {
                    "video_id": "v1",
                    "url": "https://www.tiktok.com/@u/video/1",
                    "target": "Clima",
                    "anotacoes": ["A Favor", "Contra"],
                    "discordancia_ordinal": 3.0,
                }
            ],
        },
        results_df=resultados_df,
    )
    assert "multimodal-insights-section" in html_dash
    assert "vote-meta-pill" in html_dash
    assert "Irônico, sarcástico ou humorístico" in html_dash

    # Verifica estado vazio sem erros e tarefa sem perguntas adicionais
    html_vazio = renderizar_analise_modalidade_expressao_html(pd.DataFrame())
    assert "Ainda não há respostas de modalidade" in html_vazio
    assert renderizar_analise_modalidade_expressao_html(resultados_df, perguntas_adicionais=[]) == ""


@pytest.mark.unit
def test_tipografia_tela_rotulacao_e_revisao_recolhida() -> None:
    assert "font-size: 16px !important;" in APP_CSS
    assert "font-size: 14px !important;" in APP_CSS
    assert ".step-review-edit-btn" in APP_CSS
    assert ".video-card.video-card-enter" in APP_CSS
    pb_html = generate_progress_bar(1, 10, novo_video=True)
    assert "font-size: 12px;" in pb_html
    assert "progress-new-video-pill" not in pb_html
    rev_html = renderizar_revisao_etapas_html([(1, "posicao", "Pergunta 1", "A Favor")])
    assert "Alterar" in rev_html
    assert "A Favor" in rev_html


@pytest.mark.unit
def test_perguntas_personalizaveis_zero_adicionais_e_quarta_pergunta_custom(tmp_path: Path) -> None:
    banco = BancoDadosSQLite(tmp_path / "custom_q.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("admin_custom", "SenhaForte123", email="custom@ufmg.br")

    # 1) Tarefa com 0 perguntas adicionais -> salva direto apos P1
    t_unica = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=2,
        numero_vagas=1,
        codigo_convite="TOK-1Q01",
        perguntas_adicionais=[],
        permitir_admin_como_rotulador=True,
    )
    assert t_unica["perguntas_adicionais"] == []

    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    h = _extrair_handlers(app)
    sessao_base = {"usuario_id": int(u["usuario_id"]), "nome_usuario": "admin_custom", "nome_completo": ""}
    res_abrir_1q = h["processar_acao_hub"](f"rotular:{t_unica['tarefa_id']}", sessao_base)
    sessao_1q = res_abrir_1q[-1]
    assert sessao_1q["perguntas_adicionais"] == []
    assert "Pergunta 1/" not in str(res_abrir_1q[9])

    res_salva_1q = h["salvar_resposta_rotulador"]("A Favor", sessao_1q)
    assert "resposta salva com sucesso." in str(res_salva_1q[4]).lower()
    df_1q = repo_e.carregar_anotacoes_tarefa_df(int(t_unica["tarefa_id"]))
    assert len(df_1q) == 1
    assert df_1q.loc[0, "stance"] == "A Favor"
    assert df_1q.loc[0, "modalidade_influente"] == ""
    assert df_1q.loc[0, "forma_expressao"] == ""

    # 2) Tarefa com 4 perguntas (P1 + 3 adicionais customizadas) via handlers do wizard
    add_res = h["adicionar_pergunta_wizard"](
        2,
        ["modalidade_influente", "forma_expressao", "", "", "", ""],
        PERGUNTA_MODALIDADE_MIDIA, "\n".join(OPCOES_MODALIDADE_MIDIA),
        PERGUNTA_FORMA_EXPRESSAO, "\n".join(OPCOES_FORMA_EXPRESSAO),
    )
    assert add_res[0] == 3
    assert add_res[4]["visible"] is True

    rem_res = h["remover_pergunta_wizard_0"](
        3,
        add_res[1],
        PERGUNTA_MODALIDADE_MIDIA, "\n".join(OPCOES_MODALIDADE_MIDIA),
        PERGUNTA_FORMA_EXPRESSAO, "\n".join(OPCOES_FORMA_EXPRESSAO),
        "Qual emoção predomina?", "Raiva\nAlegria\nIndiferença",
    )
    assert rem_res[0] == 2
    assert rem_res[1][0] == "forma_expressao"

    rest_res = h["restaurar_perguntas_padrao_wizard"]()
    assert rest_res[0] == 2
    assert rest_res[1][:2] == ["modalidade_influente", "forma_expressao"]

    t_custom = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=2,
        numero_vagas=1,
        codigo_convite="TOK-4Q01",
        perguntas_adicionais=[
            {
                "chave": "modalidade_influente",
                "enunciado": PERGUNTA_MODALIDADE_MIDIA,
                "opcoes": list(OPCOES_MODALIDADE_MIDIA),
            },
            {
                "chave": "forma_expressao",
                "enunciado": PERGUNTA_FORMA_EXPRESSAO,
                "opcoes": list(OPCOES_FORMA_EXPRESSAO),
            },
            {
                "chave": "emocao_predominante",
                "enunciado": "Qual emoção predomina no vídeo?",
                "opcoes": ["Raiva", "Alegria", "Indiferença"],
            },
        ],
        permitir_admin_como_rotulador=True,
    )
    t4_id = int(t_custom["tarefa_id"])
    assert len(t_custom["perguntas_adicionais"]) == 3

    res_abrir_4q = h["processar_acao_hub"](f"rotular:{t4_id}", sessao_base)
    assert "Pergunta 1/4" in str(res_abrir_4q[9])
    r1 = h["salvar_resposta_rotulador"]("Contra", res_abrir_4q[-1])
    assert "Pergunta 2/4" in r1[1]
    r2 = h["salvar_resposta_rotulador"]("Texto na tela do vídeo", r1[-1])
    assert "Pergunta 3/4" in r2[1]
    r3 = h["salvar_resposta_rotulador"]("Implícito e indireto", r2[-1])
    assert "Pergunta 4/4" in r3[1]
    assert "Qual emoção predomina no vídeo?" in r3[1]
    r4 = h["salvar_resposta_rotulador"]("Raiva", r3[-1])
    assert "resposta salva com sucesso." in str(r4[4]).lower()

    df_4q = repo_e.carregar_anotacoes_tarefa_df(t4_id)
    assert len(df_4q) == 1
    assert df_4q.loc[0, "stance"] == "Contra"
    assert df_4q.loc[0, "modalidade_influente"] == "Texto na tela do vídeo"
    assert df_4q.loc[0, "forma_expressao"] == "Implícito e indireto"
    assert df_4q.loc[0, "emocao_predominante"] == "Raiva"

    # Export CSV inclui a coluna customizada e dashboard renderiza o card da 4a pergunta
    caminhos = admin.exportar_arquivos_console(t4_id, diretorio_destino=tmp_path / "exp_4q")
    df_csv = pd.read_csv(caminhos.arquivo_resultados, dtype=str).fillna("")
    assert "emocao_predominante" in df_csv.columns
    assert df_csv.loc[0, "emocao_predominante"] == "Raiva"

    html_4q = renderizar_analise_modalidade_expressao_html(
        df_4q,
        perguntas_adicionais=t_custom["perguntas_adicionais"],
    )
    assert "Qual emoção predomina no vídeo?" in html_4q
    assert "Raiva" in html_4q


@pytest.mark.unit
def test_regra_condicional_video_nao_relacionado_p1_e_p3(tmp_path: Path) -> None:
    banco = BancoDadosSQLite(tmp_path / "nao_rel.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("rot_nrel", "SenhaForte123", email="nrel@ufmg.br")
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=3,
        numero_vagas=1,
        codigo_convite="TOK-NREL1",
        permitir_admin_como_rotulador=True,
    )
    t_id = int(tarefa["tarefa_id"])

    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    h = _extrair_handlers(app)
    sessao = h["processar_acao_hub"](
        f"rotular:{t_id}",
        {"usuario_id": int(u["usuario_id"]), "nome_usuario": "rot_nrel", "nome_completo": ""},
    )[-1]

    # Video 1: P1 = "Vídeo não relacionado ao target" -> exibe P2 (Pergunta 2/2), NAO exibe P3,
    # e ao concluir P2 salva P3 automaticamente como "Vídeo não relacionado ao target"
    res_p1 = h["salvar_resposta_rotulador"]("Vídeo não relacionado ao target", sessao)
    assert PERGUNTA_MODALIDADE_MIDIA in res_p1[1]
    assert "Pergunta 2/2" in res_p1[1]
    assert res_p1[-1]["etapa_anotacao"] == "modalidade"

    res_p2 = h["salvar_resposta_rotulador"]("Elementos visuais", res_p1[-1])
    assert "resposta salva com sucesso." in str(res_p2[4]).lower()
    assert res_p2[-1]["etapa_anotacao"] == "posicao"

    df_1 = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert len(df_1) == 1
    assert df_1.loc[0, "stance"] == "Vídeo não relacionado ao target"
    assert df_1.loc[0, "modalidade_influente"] == "Elementos visuais"
    assert df_1.loc[0, "forma_expressao"] == "Vídeo não relacionado ao target"

    # Video 2: P1 = "Neutro" -> exibe P2 (Pergunta 2/3) e P3 (Pergunta 3/3) OMITINDO "Vídeo não relacionado ao target"
    res_v2_p1 = h["salvar_resposta_rotulador"]("Neutro", res_p2[-1])
    assert "Pergunta 2/3" in res_v2_p1[1]
    res_v2_p2 = h["salvar_resposta_rotulador"]("Descrição do vídeo", res_v2_p1[-1])
    assert "Pergunta 3/3" in res_v2_p2[1]
    opcoes_p3 = [c[0] if isinstance(c, tuple) else c for c in res_v2_p2[3]["choices"]]
    assert "Vídeo não relacionado ao target" not in opcoes_p3
    assert len(opcoes_p3) == 4

    # Alterar P1 estando na P3 para "Vídeo não relacionado ao target" oculta P3 e salva direto apos P2
    res_edit = h["editar_etapa_rotulador"]("posicao:999", "Explícito e direto", res_v2_p2[-1])
    res_alt_p1 = h["salvar_resposta_rotulador"]("Vídeo não relacionado ao target", res_edit[-1])
    assert "Pergunta 2/2" in res_alt_p1[1]
    assert res_alt_p1[8] == ""  # P3 foi removida do rascunho/revisao abaixo
    res_alt_p2 = h["salvar_resposta_rotulador"]("Descrição do vídeo", res_alt_p1[-1])
    assert "resposta salva com sucesso." in str(res_alt_p2[4]).lower()

    df_2 = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert len(df_2) == 2
    assert df_2.loc[1, "stance"] == "Vídeo não relacionado ao target"
    assert df_2.loc[1, "forma_expressao"] == "Vídeo não relacionado ao target"

    # Backend rejeita explicitamente "Vídeo não relacionado ao target" na P3 quando P1 != nao relacionado
    aid_3 = res_alt_p2[-1]["assignment_id"]
    with pytest.raises(ValueError, match="só pode ser usada quando a Pergunta 1"):
        fila.salvar_anotacao_e_avancar(
            tarefa_id=t_id,
            nome_usuario="rot_nrel",
            assignment_id=aid_3,
            posicao="A Favor",
            tempo_analise_segundos=12.0,
            modalidade_influente="Texto na tela do vídeo",
            forma_expressao="Vídeo não relacionado ao target",
        )


@pytest.mark.unit
def test_opcao_pesquisa_fontes_externas_definicao_padrao_e_persistencia(tmp_path: Path) -> None:
    opcao_externa = "Precisei pesquisar sobre o contexto em fontes externas"
    assert OPCOES_MODALIDADE_MIDIA == (
        "Texto na tela do vídeo",
        "Áudio/transcrição do vídeo",
        "Descrição do vídeo",
        "Elementos visuais",
        opcao_externa,
        "Nenhum dos anteriores",
    )
    perguntas_padrao = obter_perguntas_adicionais_padrao()
    assert perguntas_padrao[0]["chave"] == "modalidade_influente"
    assert perguntas_padrao[0]["opcoes"] == list(OPCOES_MODALIDADE_MIDIA)
    assert perguntas_padrao[0]["opcoes"][-2] == opcao_externa
    assert perguntas_padrao[0]["opcoes"][-1] == "Nenhum dos anteriores"

    banco = BancoDadosSQLite(tmp_path / "fontes_externas.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("rot_ext", "SenhaForte123", email="rot_ext@ufmg.br")
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=2,
        numero_vagas=1,
        codigo_convite="TOK-EXT01",
        permitir_admin_como_rotulador=True,
    )
    t_id = int(tarefa["tarefa_id"])
    estado = fila.aceitar_aviso_conteudo_sensivel(t_id, "rot_ext")
    aid_1 = estado["video_atual"]["assignment_id"]

    res = fila.salvar_anotacao_e_avancar(
        tarefa_id=t_id,
        nome_usuario="rot_ext",
        assignment_id=aid_1,
        posicao="Contra",
        tempo_analise_segundos=24.3,
        modalidade_influente=opcao_externa,
        forma_expressao="Implícito e indireto",
    )
    assert res["anotacao_salva"]["modalidade_influente"] == opcao_externa

    # Verifica CSV exportado e leitura retrocompativel
    caminhos = admin.exportar_arquivos_console(t_id, diretorio_destino=tmp_path / "exp_ext")
    df_csv = pd.read_csv(caminhos.arquivo_resultados, dtype=str).fillna("")
    assert df_csv.loc[0, "modalidade_influente"] == opcao_externa
    df_lido = ler_resultados(caminhos.arquivo_resultados)
    assert df_lido.loc[0, "modalidade_influente"] == opcao_externa

    # Verifica diario append-only e reconstrucao do banco
    consolidado = banco.diario_anotacoes.ler_registros_consolidados()
    assert consolidado[f"{t_id}:{aid_1}"]["modalidade_influente"] == opcao_externa
    banco.executar("DELETE FROM anotacoes WHERE tarefa_id = ?;", (t_id,))
    assert banco.diario_anotacoes.reconstruir_banco(banco, tarefa_id=t_id) == 1
    df_reconstruido = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert df_reconstruido.loc[0, "modalidade_influente"] == opcao_externa


@pytest.mark.unit
def test_ui_e_dashboard_opcao_pesquisa_fontes_externas(tmp_path: Path) -> None:
    opcao_externa = "Precisei pesquisar sobre o contexto em fontes externas"
    banco = BancoDadosSQLite(tmp_path / "ui_ext.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)

    u = auth.cadastrar_usuario("rot_ui_ext", "SenhaForte123", email="rot_ui_ext@ufmg.br")
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(u["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=2,
        numero_vagas=1,
        codigo_convite="TOK-UIEXT1",
        permitir_admin_como_rotulador=True,
    )
    t_id = int(tarefa["tarefa_id"])

    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    h = _extrair_handlers(app)
    sessao = h["processar_acao_hub"](
        f"rotular:{t_id}",
        {"usuario_id": int(u["usuario_id"]), "nome_usuario": "rot_ui_ext", "nome_completo": ""},
    )[-1]

    # Fluxo P1 -> P2 (seleciona fontes externas) -> P3 -> salva
    res_p1 = h["salvar_resposta_rotulador"]("A Favor", sessao)
    opcoes_p2 = [c[0] if isinstance(c, tuple) else c for c in res_p1[3]["choices"]]
    assert opcao_externa in opcoes_p2

    res_p2 = h["salvar_resposta_rotulador"](opcao_externa, res_p1[-1])
    assert opcao_externa in res_p2[7]  # revisao recolhida acima da P3
    res_p3 = h["salvar_resposta_rotulador"]("Implícito e indireto", res_p2[-1])
    assert "resposta salva com sucesso." in str(res_p3[4]).lower()

    df_anot = repo_e.carregar_anotacoes_tarefa_df(t_id)
    assert len(df_anot) == 1
    assert df_anot.loc[0, "modalidade_influente"] == opcao_externa

    # Verifica dashboard analitico, matriz cruzada, badge predominante e cores distintas
    html_secao = renderizar_analise_modalidade_expressao_html(df_anot)
    assert opcao_externa in html_secao
    assert f"Predominante: <strong>{opcao_externa}</strong> (100%)" in html_secao
    assert "Modalidade Influente × Forma de Expressão" in html_secao
    assert "#704c8a" in html_secao
    assert "#626b73" in html_secao

    html_dash = agreement_summary(
        agreement_data={
            "alfa": 0.0,
            "videos_com_multiplas_anotacoes": 1,
            "anotacoes_consideradas": 1,
            "videos_com_discordancia": [
                {
                    "video_id": str(df_anot.loc[0, "video_id"]),
                    "url": str(df_anot.loc[0, "url"]),
                    "target": str(df_anot.loc[0, "target"]),
                    "anotacoes": ["A Favor"],
                    "discordancia_ordinal": 1.0,
                }
            ],
        },
        results_df=df_anot,
    )
    assert opcao_externa in html_dash
    assert "vote-meta-pill" in html_dash


@pytest.mark.unit
def test_opcoes_padrao_primeira_pergunta_inclui_nao_sei_como_ultima_opcao(tmp_path: Path) -> None:
    #arrange
    banco = BancoDadosSQLite(tmp_path / "p1_default.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    usuario = auth.cadastrar_usuario("admin_p1_def", "SenhaForte123", email="p1def@ufmg.br")

    #act
    tarefa = admin.criar_nova_tarefa(
        usuario_administrador_id=int(usuario["usuario_id"]),
        pool_videos=_criar_pool_videos(),
        quantidade_videos_principal=2,
        numero_vagas=1,
        codigo_convite="TOK-P1DEF",
        permitir_admin_como_rotulador=True,
    )
    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    handlers = _extrair_handlers(app)
    sessao = handlers["processar_acao_hub"](
        f"rotular:{tarefa['tarefa_id']}",
        {"usuario_id": int(usuario["usuario_id"]), "nome_usuario": "admin_p1_def", "nome_completo": ""},
    )[-1]
    res_nao_sei = handlers["salvar_resposta_rotulador"]("Não sei", sessao)

    #assert
    assert OPCOES_TAREFA_PADRAO == (
        "Contra",
        "A Favor",
        "Neutro",
        "Vídeo não relacionado ao target",
        "Não sei",
    )
    assert tarefa["opcoes_posicao"] == list(OPCOES_TAREFA_PADRAO)
    assert tarefa["opcoes_posicao"][-1] == "Não sei"
    assert res_nao_sei[-1]["etapa_anotacao"] == "posicao"
    df_anot = repo_e.carregar_anotacoes_tarefa_df(int(tarefa["tarefa_id"]))
    assert df_anot.loc[0, "stance"] == "Não sei"
    assert df_anot.loc[0, "modalidade_influente"] == ""
    assert df_anot.loc[0, "forma_expressao"] == ""


@pytest.mark.unit
def test_limpar_opcoes_linhas_e_validadores_preservam_virgulas_nas_alternativas() -> None:
    #arrange
    texto_multilinha = (
        "Explícito e direto\n"
        "Implícito e indireto\n"
        "Irônico, sarcástico ou humorístico\n"
        "Vídeo neutro ou sem posicionamento claro"
    )

    #act
    limpas_str = limpar_opcoes_linhas(texto_multilinha)
    limpas_lista = limpar_opcoes_linhas(list(OPCOES_FORMA_EXPRESSAO))
    validadas_multilinha = validar_opcoes_tarefa(texto_multilinha)
    validadas_lista = validar_opcoes_tarefa(["Contra, com ressalvas", "A Favor, sem ressalvas"])
    combinacoes = gerar_combinacoes_rotulos(["Contra, parcial", "A Favor"])
    tabela_df = gerar_tabela_penalidades_df("Contra, parcial\nA Favor\nNeutro")

    #assert
    assert limpas_str == [
        "Explícito e direto",
        "Implícito e indireto",
        "Irônico, sarcástico ou humorístico",
        "Vídeo neutro ou sem posicionamento claro",
    ]
    assert "Irônico, sarcástico ou humorístico" in limpas_lista
    assert "Irônico" not in limpas_lista
    assert "sarcástico ou humorístico" not in limpas_lista
    assert validadas_multilinha == limpas_str
    assert validadas_lista == ["Contra, com ressalvas", "A Favor, sem ressalvas"]
    assert list(combinacoes.keys()) == ["Contra, parcial|A Favor"]
    assert len(tabela_df) == 3
    assert "Contra, parcial" in set(tabela_df["Opção A"]).union(set(tabela_df["Opção B"]))


@pytest.mark.unit
def test_wizard_submeter_nova_tarefa_nao_divide_opcao_com_virgula_na_p3(tmp_path: Path) -> None:
    #arrange
    banco = BancoDadosSQLite(tmp_path / "wizard_virgula.db")
    repo_u = RepositorioUsuarios(banco)
    repo_e = RepositorioEstudo(banco, repo_u)
    auth = ServicoAutenticacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e, rodadas_bcrypt=4)
    admin = ServicoAdministracao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    fila = ServicoFilaAnotacao(banco=banco, repo_usuarios=repo_u, repo_estudo=repo_e)
    usuario = auth.cadastrar_usuario("adm_virgula", "SenhaForte123", email="virgula@ufmg.br")

    csv_videos = tmp_path / "videos_virgula.csv"
    _criar_pool_videos().to_csv(csv_videos, index=False)

    app = construir_interface(servico_auth=auth, servico_fila=fila, servico_admin=admin)
    handlers = _extrair_handlers(app)
    sessao = {
        "usuario_id": int(usuario["usuario_id"]),
        "nome_usuario": "adm_virgula",
        "nome_completo": "Admin Virgula",
    }
    opcoes_p1_txt = "\n".join(OPCOES_TAREFA_PADRAO)
    tabela_df = gerar_tabela_penalidades_df(opcoes_p1_txt)

    #act
    handlers["submeter_nova_tarefa"](
        sessao,
        "Estudo Preserva Virgula",
        "Qual a posição?",
        opcoes_p1_txt,
        tabela_df,
        1,
        0,
        "TOK-VIRG01",
        True,
        str(csv_videos),
        2,
        2,
        ["modalidade_influente", "forma_expressao", "", "", "", ""],
        PERGUNTA_MODALIDADE_MIDIA,
        "\n".join(OPCOES_MODALIDADE_MIDIA),
        PERGUNTA_FORMA_EXPRESSAO,
        "\n".join(OPCOES_FORMA_EXPRESSAO),
    )

    #assert
    tarefas = repo_e.listar_tarefas()
    assert len(tarefas) == 1
    tarefa_criada = tarefas[0]
    assert tarefa_criada["opcoes_posicao"][-1] == "Não sei"
    p3_cfg = next(p for p in tarefa_criada["perguntas_adicionais"] if p["chave"] == "forma_expressao")
    assert p3_cfg["opcoes"] == list(OPCOES_FORMA_EXPRESSAO)
    assert "Irônico, sarcástico ou humorístico" in p3_cfg["opcoes"]
    assert "Irônico" not in p3_cfg["opcoes"]
    assert "sarcástico ou humorístico" not in p3_cfg["opcoes"]
