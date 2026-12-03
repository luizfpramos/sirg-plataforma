"""2.25: o fundo some por baixo dos blocos de imagem, gráfico e tabela; texto curto; tabela com texto e células
mescladas (com larguras e limites)."""
import io
import json
import shutil
import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from PIL import Image

from relatorio import apresentacao as A
from relatorio import consistencia
from relatorio import fluxo as F
from relatorio import fundo as FU
from relatorio import mesclas as M
from relatorio import servicos as S
from relatorio.calculo import Calculadora
from relatorio.construtor import quadro
from relatorio.models import Bloco, Quadro, Valor

from .test_editor_blocos import BaseEditor, caixa


class BaseComMidia(BaseEditor):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media = tempfile.mkdtemp()
        cls._media = override_settings(MEDIA_ROOT=cls.media)
        cls._media.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media.disable()
        shutil.rmtree(cls.media, ignore_errors=True)
        super().tearDownClass()


# --- fundo ------------------------------------------------------------------------------------------------------
class FundoPorBaixoTests(BaseComMidia):
    def setUp(self):
        super().setUp()
        self.entrar()

    def criar_imagem(self, **extra):
        r, j = self.acao("criar", {"tipo": "imagem", "secao": self.s1.pk, "x": 400, "y": 300, "w": 200, "h": 150, **extra})
        self.assertEqual(r.status_code, 200, j)
        return Bloco.objects.get(pk=j["selecionar"][0]), j

    def test_imagem_nova_apaga_o_fundo_e_fica_transparente(self):
        b, j = self.criar_imagem()
        self.assertTrue(b.config["apagar_fundo"])
        self.assertTrue(next(x for x in j["blocos"] if x["id"] == b.pk)["apagar_fundo"])
        self.pg.refresh_from_db()
        areas = FU.areas_dos_blocos(self.pg)
        self.assertEqual(areas, [{"tipo": "apagar", "x": 400.0, "y": 300.0, "w": 200.0, "h": 150.0, "bloco": b.pk}])
        self.assertEqual(self.pg.ajustes_fundo, [])               # nada fica gravado na lista da página
        self.assertIn("/arquivos/fundos/", j["fundo_url"])
        self.assertEqual(self.client.get(j["fundo_url"]).status_code, 200)
        m = A.caixa_na_pagina(b, {})
        self.assertIn("background:transparent", m["caixa_css"])

    def test_o_fundo_acompanha_o_bloco(self):
        b, j = self.criar_imagem()
        url1 = j["fundo_url"]
        r, j = self.acao("salvar", {"id": b.pk, "x": 100, "y": 100, "w": 200, "h": 150})
        self.assertNotEqual(j["fundo_url"], url1)
        self.pg.refresh_from_db()
        self.assertEqual(FU.areas_dos_blocos(self.pg)[0]["x"], 100.0)
        r, j = self.acao("apagar", {"id": b.pk})
        self.assertEqual(j["fundo_url"], "/static/rg2025/p001.jpg")      # sem bloco: o fundo do PDF, fixo

    def test_desmarcado_o_fundo_fica(self):
        b, j = self.criar_imagem(apagar_fundo=False)
        self.assertFalse(b.config["apagar_fundo"])
        self.assertEqual(j["fundo_url"], "/static/rg2025/p001.jpg")
        r, j = self.acao("salvar", {"id": b.pk, "apagar_fundo": True})
        self.assertIn("/arquivos/fundos/", j["fundo_url"])

    def test_imagem_ajustada_cobre_a_area_com_a_cor_em_volta(self):
        self.criar_imagem()
        self.pg.refresh_from_db()
        im = Image.open(self.pg.fundo_caminho).convert("RGB")
        k = im.size[0] / self.pg.largura
        cores = {im.getpixel((round(x * k), round(y * k))) for x in (420, 500, 580) for y in (320, 380, 430)}
        self.assertEqual(len(cores), 1)                                # a área ficou de uma cor só

    def test_blocos_antigos_sem_a_marca_nao_mudam(self):
        Bloco.objects.create(secao=self.s1, pagina=self.pg, tipo=Bloco.IMAGEM, ordem=5010,
                             config={"caixa": {"x": 10, "y": 10, "w": 100, "h": 100}})
        self.assertEqual(FU.areas_dos_blocos(self.pg), [])
        self.assertEqual(self.pg.fundo_url, "/static/rg2025/p001.jpg")

    def test_texto_nao_apaga_o_fundo(self):
        Bloco.objects.create(secao=self.s1, pagina=self.pg, tipo=Bloco.TEXTO, ordem=5011,
                             config={**caixa(10, 10, 100, 100), "apagar_fundo": True})
        self.assertEqual(FU.areas_dos_blocos(self.pg), [])


# --- texto curto ------------------------------------------------------------------------------------------------
class TextoCurtoTests(BaseEditor):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from contas import servicos as CS
        from contas.models import Perfil
        cls.chefe, _ = CS.criar_usuario(login="chefe", nome="Chefe", e_master=True, senha="Senha-forte-2026")
        Perfil.objects.update(troca_senha=False)

    def criar(self, **extra):
        self.entrar()
        r, j = self.acao("criar", {"tipo": "curto", "secao": self.s1.pk, "x": 50, "y": 400, "w": 200, "h": 14, **extra})
        self.assertEqual(r.status_code, 200, j)
        return Bloco.objects.get(pk=j["selecionar"][0]), j

    def test_criar_texto_curto(self):
        b, j = self.criar()
        self.assertEqual(b.tipo, Bloco.TEXTO)
        self.assertTrue(b.config["curto"])
        self.assertEqual(b.max_caracteres, 60)
        it = next(x for x in j["blocos"] if x["id"] == b.pk)
        self.assertEqual((it["tipo_nome"], it["curto"]), ("Texto curto", True))
        b2, _ = self.criar(max=25)
        self.assertEqual(b2.max_caracteres, 25)

    def test_ligar_e_desligar_num_bloco_de_texto(self):
        self.entrar()
        r, j = self.acao("salvar", {"id": self.d.pk, "curto": True})
        self.d.refresh_from_db()
        self.assertTrue(self.d.config["curto"])
        self.assertEqual(self.d.max_caracteres, 60)
        self.acao("salvar", {"id": self.d.pk, "curto": False})
        self.d.refresh_from_db()
        self.assertNotIn("curto", self.d.config)

    def test_salvar_respeita_uma_linha_e_o_maximo(self):
        b, _ = self.criar(max=20)
        F.salvar_texto(self.chefe, b, "<p>Biotecnologia</p>")
        b.refresh_from_db()
        with self.assertRaisesMessage(F.Recusado, "no máximo 20"):
            F.salvar_texto(self.chefe, b, "<p>Biotecnologia (Nova Suíça) e mais</p>", versao=b.atualizado_em.isoformat())
        with self.assertRaisesMessage(F.Recusado, "numa linha só"):
            F.salvar_texto(self.chefe, b, "<p>Bio</p><p>tec</p>", versao=b.atualizado_em.isoformat())
        with self.assertRaisesMessage(F.Recusado, "numa linha só"):
            F.salvar_texto(self.chefe, b, "<p>Bio<br>tec</p>", versao=b.atualizado_em.isoformat())
        F.salvar_texto(self.chefe, b, "<p>Nova Suíça<br></p>", versao=b.atualizado_em.isoformat())   # <br> do fim

    def test_relatorio_marca_o_bloco(self):
        b, _ = self.criar()
        self.entrar("chefe")
        h = self.client.get("/ciclos/2030/escrever/").content.decode()
        self.assertIn('data-curto="1"', h)
        self.assertIn('aria-multiline="false"', h)


# --- mesclas ----------------------------------------------------------------------------------------------------
class NormalizarMesclasTests(SimpleTestCase):
    L, C = ["a", "b", "c"], ["", "x", "y"]

    def test_valida(self):
        ok = M.normalizar({"mesclas": [{"l": "a", "c": "", "nl": 2, "nc": 1}, {"l": "a", "c": "x", "nl": 1, "nc": 2}],
                           "larguras": {"": 30, "x": "40"}, "limites": {"y": "350"}, "rotulos": " Objetivo "},
                          self.L, self.C)
        self.assertEqual(ok, {"mesclas": [{"l": "a", "c": "", "nl": 2, "nc": 1}, {"l": "a", "c": "x", "nl": 1, "nc": 2}],
                              "larguras": {"": 30.0, "x": 40.0}, "limites": {"y": 350}, "rotulos": "Objetivo"})
        self.assertEqual(M.normalizar({}, self.L, self.C), {})

    def test_recusa(self):
        for ruim in ({"mesclas": [{"l": "z", "c": "", "nl": 2, "nc": 1}]},
                     {"mesclas": [{"l": "a", "c": "x", "nl": 1, "nc": 1}]},
                     {"mesclas": [{"l": "b", "c": "x", "nl": 3, "nc": 1}]},
                     {"mesclas": [{"l": "a", "c": "x", "nl": 2, "nc": 1}, {"l": "b", "c": "x", "nl": 1, "nc": 2}]},
                     {"larguras": {"x": 99}}, {"larguras": {"": 50, "x": 40, "y": 30}}, {"limites": {"": 10}},
                     {"limites": {"x": 0}}, "texto"):
            with self.assertRaises(M.Invalido, msg=ruim):
                M.normalizar(ruim, self.L, self.C)

    def test_mapa_ignora_o_que_nao_cabe(self):
        anc, cob = M.mapa({"mesclas": [{"l": "b", "c": "", "nl": 5, "nc": 1}, {"l": "z", "c": "x", "nl": 2, "nc": 1},
                                       {"l": "c", "c": "", "nl": 1, "nc": 2}]}, self.L, self.C)
        self.assertEqual(anc, {(1, 0): (2, 1)})          # cortada na borda; a de "z" e a sobreposta ficam de fora
        self.assertEqual(cob, {(2, 0)})

    def test_larguras(self):
        self.assertEqual(M.larguras({"larguras": {"": 40}}, self.C), [40.0, 30.0, 30.0])
        self.assertIsNone(M.larguras({}, self.C))


class TabelaMescladaTests(BaseComMidia):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.q = quadro(cls.s1, "riscos", "Riscos", [("r1", "Risco 1"), ("r2", "Risco 2"), ("r3", "Risco 3")],
                       modo=Quadro.CATEGORIAS, colunas=[("causa", "Causa"), ("resposta", "Resposta")], tipo=Quadro.TEXTO,
                       setor_sigla="DIRGRAD")
        cls.q.layout = {"mesclas": [{"l": "r1", "c": "", "nl": 2, "nc": 1}, {"l": "r1", "c": "resposta", "nl": 2, "nc": 1}],
                        "limites": {"causa": 30}, "larguras": {"": 20, "causa": 40}, "rotulos": "Objetivo"}
        cls.q.save()
        cls.tab = Bloco.objects.create(secao=cls.s1, pagina=cls.pg, tipo=Bloco.TABELA, quadro=cls.q, ordem=5020,
                                       config={"caixa": {"x": 50, "y": 300, "w": 600, "h": 200}})

    def cel(self, linha, coluna):
        return self.q.linhas.get(chave=linha), self.q.colunas.get(chave=coluna)

    def test_tabela_traz_rowspan_e_some_com_as_cobertas(self):
        t = A.tabela_quadro(Calculadora(self.c), self.q)
        l1, l2 = t["linhas"][0]["celulas"], t["linhas"][1]["celulas"]
        self.assertEqual([(x["rs"], x["cs"]) for x in l1], [(2, 1), (1, 1), (2, 1)])
        self.assertEqual(len(l2), 1)                       # só "causa" do risco 2 aparece
        self.assertEqual(t["larguras"], [20.0, 40.0, 40.0])
        self.assertEqual(t["rotulos"], "Objetivo")

    def test_cobertas_nao_contam_como_a_preencher(self):
        calc = Calculadora(self.c)
        faltas = [p for p in consistencia.verificar(self.c, calc, [self.q]) if p.severidade == "falta"]
        self.assertEqual(len(faltas), 5)                   # 6 células menos a coberta de "resposta"
        self.assertEqual(A.progresso_quadro(calc, self.q), (0, 5))

    def test_salvar_recusa_a_coberta_e_o_que_passa_do_limite(self):
        with self.assertRaisesMessage(S.Recusado, "mesclagem"):
            S.salvar_valor(self.ana, *self.cel("r2", "resposta"), "Mitigar")
        with self.assertRaisesMessage(S.Recusado, "no máximo 30"):
            S.salvar_valor(self.ana, *self.cel("r1", "causa"), "x" * 31)
        v = S.salvar_valor(self.ana, *self.cel("r1", "resposta"), "Mitigar com treinamento.\nRever em 2027.")
        self.assertEqual(v.texto, "Mitigar com treinamento.\nRever em 2027.")

    def test_texto_longo_nao_e_cortado(self):
        self.q.layout = {}
        self.q.save()
        v = S.salvar_valor(self.ana, *self.cel("r1", "resposta"), "y" * 1200)
        self.assertEqual(len(v.texto), 1200)

    def test_relatorio_mostra_a_mescla_e_a_celula_para_escrever(self):
        self.entrar("ana")
        h = self.client.get("/ciclos/2030/escrever/").content.decode()
        self.assertIn('rowspan="2"', h)
        self.assertIn('class=" sirg-cel pode vazio"', h)
        self.assertIn('data-max="30"', h)
        self.assertIn('<col style="width:20.00%">', h)
        r = self.client.post("/ciclos/2030/celula/", json.dumps({"linha": self.cel("r1", "causa")[0].pk,
                             "coluna": self.cel("r1", "causa")[1].pk, "valor": "Falta de pessoal", "anterior": ""}),
                             content_type="application/json")
        self.assertTrue(r.json()["ok"])
        r = self.client.post("/ciclos/2030/escrever/atualizar/", json.dumps({"quadros": ["riscos"]}),
                             content_type="application/json")
        self.assertIn("Falta de pessoal", r.json()["blocos"][str(self.tab.pk)]["html"])

    def test_tela_de_mesclas(self):
        self.entrar("ana")
        self.assertEqual(self.client.get(reverse("quadro_mesclas", args=[2030, "riscos"])).status_code, 403)
        self.entrar()
        r = self.client.get(reverse("quadro_mesclas", args=[2030, "riscos"]))
        self.assertContains(r, 'id="mx-grade"')
        self.assertEqual(r.context["dados"]["colunas"][0]["chave"], "")
        url = reverse("quadro_mesclas", args=[2030, "riscos"])
        r = self.client.post(url, json.dumps({"layout": {"mesclas": [{"l": "r2", "c": "causa", "nl": 2, "nc": 1}]}}),
                             content_type="application/json")
        self.assertTrue(r.json()["ok"], r.json())
        self.q.refresh_from_db()
        self.assertEqual(self.q.layout, {"mesclas": [{"l": "r2", "c": "causa", "nl": 2, "nc": 1}]})
        r = self.client.post(url, json.dumps({"layout": {"mesclas": [{"l": "r3", "c": "causa", "nl": 2, "nc": 1}]}}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_word_das_paginas_mescla(self):
        from relatorio.exportar_paginas import _tabela_xml
        xml = _tabela_xml(A.tabela_quadro(Calculadora(self.c), self.q), 600)
        self.assertEqual(xml.count('<w:vMerge w:val="restart"/>'), 2)
        self.assertEqual(xml.count("<w:vMerge/>"), 2)
        self.assertIn("Objetivo", xml)

    def test_word_corrido_mescla(self):
        from docx import Document
        from relatorio.exportar_docx import _tabela

        class Cont:
            tabela = 0
        Valor.objects.create(linha=self.q.linhas.get(chave="r1"), coluna=self.q.colunas.get(chave="resposta"),
                             texto="Mitigar")
        doc = Document()
        _tabela(doc, A.tabela_quadro(Calculadora(self.c), self.q), "Riscos", Cont())
        t = doc.tables[-1]
        self.assertIs(t.cell(1, 2)._tc, t.cell(2, 2)._tc)        # a mesma célula nas duas linhas
        self.assertEqual(t.cell(1, 2).text, "Mitigar")
        buf = io.BytesIO()
        doc.save(buf)
        self.assertGreater(len(buf.getvalue()), 1000)

    def test_editor_de_blocos_aponta_a_tela_de_mesclas(self):
        self.entrar()
        r, j = self.acao("salvar", {"id": self.tab.pk})
        it = next(x for x in j["blocos"] if x["id"] == self.tab.pk)
        self.assertEqual(it["quadro_chave"], "riscos")
        js = (Path(__file__).resolve().parents[2] / "static" / "js" / "editor_blocos.js").read_text(encoding="utf-8")
        self.assertIn("/mesclas/?voltar=", js)
