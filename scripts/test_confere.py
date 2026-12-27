#!/usr/bin/env python3
"""Testes de scripts/confere.py sem rede: a função que baixa é trocada por uma falsa.

Uso: python -X utf8 scripts/test_confere.py
"""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import confere  # noqa: E402

confere.PAUSA_CROSSREF = 0
confere.ano_da_pagina = lambda url: None

TITULO = "O ensino de história nas escolas públicas"
URL_REGISTRO = "https://oasisbr.ibict.br/vufind/Record/oai_teste_1"

VAZIO = ({"resultCount": 0}, None)
SEM_ITEMS = ({"message": {"items": []}}, None)
NAO_404 = (None, "HTTP 404")


def fake_baixa(**respostas):
    """Falsa função de download: devolve (dados, erro) de acordo com a base da URL."""
    padrao = {
        "crossref_doi": NAO_404,
        "handle": ({"responseCode": 1}, None),
        "oasisbr": VAZIO,
        "bdtd": VAZIO,
        "crossref_texto": SEM_ITEMS,
    }
    padrao.update(respostas)

    def _baixa(url):
        if "doi.org/api/handles" in url:
            chave = "handle"
        elif "api.crossref.org/works?" in url:
            chave = "crossref_texto"
        elif "api.crossref.org/works/" in url:
            chave = "crossref_doi"
        elif "oasisbr" in url:
            chave = "oasisbr"
        elif "bdtd" in url:
            chave = "bdtd"
        else:
            raise AssertionError(f"URL inesperada: {url}")
        return padrao[chave]

    return _baixa


def resposta_vufind(*registros):
    return ({"resultCount": len(registros), "records": list(registros)}, None)


def registro(titulo=TITULO, autores=("Ribeiro, Mariana",), anos=(2012,), primary=None, url=URL_REGISTRO):
    return {
        "title": titulo,
        "urls": [{"url": url}],
        "publicationDates": [str(a) for a in anos],
        "authors": {
            "primary": {a: [] for a in autores} if primary is None else primary,
            "secondary": {},
            "corporate": [],
        },
        "id": "oai:teste",
        "formats": ["info:eu-repo/semantics/article"],
    }


def resposta_crossref(titulo=TITULO, autores=(("Ribeiro", "Mariana"),), ano=2012, doi="10.1234/abc",
                      subtitulo=None, url="https://doi.org/10.1234/abc"):
    mensagem = {
        "title": [titulo],
        "DOI": doi,
        "URL": url,
        "author": [{"family": f, "given": g} for f, g in autores],
        "issued": {"date-parts": [[ano]]},
        "container-title": ["Revista Brasileira de Educação"],
    }
    if subtitulo:
        mensagem["subtitle"] = [subtitulo]
    return ({"status": "ok", "message": mensagem}, None)


def ref(**extra):
    base = {"ref": f"RIBEIRO, M. {TITULO}. 2012.", "titulo": TITULO,
            "autores": ["Ribeiro, Mariana"], "ano": 2012, "tipo": "artigo"}
    base.update(extra)
    return base


class ConfereTeste(unittest.TestCase):
    def setUp(self):
        self.baixa_original = confere.baixa_json
        self.addCleanup(setattr, confere, "baixa_json", self.baixa_original)

    def roda(self, referencia, **respostas):
        confere.baixa_json = fake_baixa(**respostas)
        return confere.confere_ref(referencia)

    # ---- confirmada

    def test_confirmada_pelo_oasisbr(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro()))
        self.assertEqual(r["situacao"], "confirmada")
        self.assertEqual(r["candidato"]["base"], "oasisbr")
        self.assertEqual(r["candidato"]["url"], URL_REGISTRO)
        self.assertEqual(r["candidato"]["ano"], 2012)
        self.assertEqual(r["diferencas"], [])
        self.assertEqual(r["bases"], {"oasisbr": "ok", "bdtd": "ok", "crossref-texto": "ok"})
        self.assertTrue(any("DOI não citado" in a for a in r["avisos"]))

    def test_confirmada_pelo_doi_na_crossref(self):
        r = self.roda(ref(doi="10.1234/abc"), crossref_doi=resposta_crossref())
        self.assertEqual(r["situacao"], "confirmada")
        self.assertEqual(r["candidato"]["base"], "crossref-doi")
        self.assertEqual(r["bases"]["crossref-doi"], "ok")
        self.assertNotIn("doi.org", r["bases"])  # não consultou o handle

    # ---- divergente: ano e autor

    def test_ano_errado(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro(anos=(2009,))))
        self.assertEqual(r["situacao"], "divergente")
        self.assertEqual([d["campo"] for d in r["diferencas"]], ["ano"])
        self.assertEqual(r["diferencas"][0]["citado"], 2012)
        self.assertIn("2009", r["diferencas"][0]["encontrado"])

    def test_ano_com_um_ano_de_diferenca_e_aviso_nao_divergencia(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro(anos=(2011,))))
        self.assertEqual(r["situacao"], "confirmada")
        self.assertEqual(r["diferencas"], [])
        self.assertTrue(any("1 ano" in a for a in r["avisos"]))

    def test_autor_errado(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro(autores=("Santos, Pedro",))))
        self.assertEqual(r["situacao"], "divergente")
        self.assertEqual([d["campo"] for d in r["diferencas"]], ["autores"])
        self.assertIn("Santos, Pedro", r["diferencas"][0]["encontrado"])

    # ---- divergente: DOI

    def test_doi_de_outro_trabalho(self):
        r = self.roda(
            ref(doi="10.9999/outro"),
            crossref_doi=resposta_crossref(titulo="Metodologia da pesquisa bibliotecária", doi="10.9999/outro"),
            oasisbr=resposta_vufind(registro()),
        )
        self.assertEqual(r["situacao"], "divergente")
        self.assertIn("doi", [d["campo"] for d in r["diferencas"]])
        self.assertEqual(r["candidato"]["base"], "oasisbr")  # melhor candidato vem de outra base

    def test_doi_que_nao_existe_com_titulo_encontrado(self):
        # a API de handles devolve HTTP 404 quando o DOI não existe
        r = self.roda(
            ref(doi="10.1234/inexistente"),
            crossref_doi=NAO_404,
            handle=NAO_404,
            oasisbr=resposta_vufind(registro()),
        )
        self.assertEqual(r["situacao"], "divergente")
        self.assertEqual([d["campo"] for d in r["diferencas"]], ["doi"])
        self.assertEqual(r["candidato"]["base"], "oasisbr")
        # mesma conclusão quando o handle responde 200 com responseCode != 1
        r2 = self.roda(
            ref(doi="10.1234/inexistente"),
            crossref_doi=NAO_404,
            handle=({"responseCode": 0}, None),
            oasisbr=resposta_vufind(registro()),
        )
        self.assertEqual(r2["situacao"], "divergente")
        self.assertEqual([d["campo"] for d in r2["diferencas"]], ["doi"])

    def test_doi_de_outra_agencia_nao_impede_confirmacao(self):
        r = self.roda(
            ref(doi="10.2000/tese"),
            crossref_doi=NAO_404,
            handle=({"responseCode": 1}, None),
            bdtd=resposta_vufind(registro(url="https://bdtd.ibict.br/vufind/Record/oai_teste_1")),
        )
        self.assertEqual(r["situacao"], "confirmada")
        self.assertEqual(r["bases"], {"crossref-doi": "ok", "doi.org": "ok", "oasisbr": "ok", "bdtd": "ok",
                                      "crossref-texto": "ok"})
        self.assertTrue(any("outra agência" in a for a in r["avisos"]))

    # ---- não encontrada / não verificada

    def test_nao_encontrada(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(), bdtd=resposta_vufind())
        self.assertEqual(r["situacao"], "nao_encontrada")
        self.assertIsNone(r["candidato"])
        self.assertTrue(any("Onde conferir" in a or "onde conferir" in a for a in r["avisos"]))

    def test_base_fora_do_ar_vira_nao_verificada(self):
        r = self.roda(ref(), oasisbr=(None, "URLError: timed out"))
        self.assertEqual(r["situacao"], "nao_verificada")
        self.assertNotEqual(r["situacao"], "nao_encontrada")
        self.assertTrue(r["bases"]["oasisbr"].startswith("falhou:"))

    def test_titulo_sem_registro_parecido_e_nenhum_candidato(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro(titulo="Catástrofes naturais no semiárido")))
        self.assertEqual(r["situacao"], "nao_encontrada")

    # ---- formatos das respostas

    def test_authors_primary_lista_vazia(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro(primary=[])))
        self.assertEqual(r["candidato"]["autores"], [])
        self.assertEqual(r["situacao"], "confirmada")  # ausência não conta contra
        self.assertTrue(any("não traz autores" in a for a in r["avisos"]))

    def test_titulo_com_subtitulo(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro(titulo=TITULO + ": um estudo de caso")))
        self.assertEqual(r["situacao"], "confirmada")
        # sentido inverso: a referência traz o subtítulo e o registro não
        r2 = self.roda(ref(titulo=TITULO + ": um estudo de caso"), oasisbr=resposta_vufind(registro()))
        self.assertEqual(r2["situacao"], "confirmada")

    def test_nome_em_ordem_direta(self):
        respostas = {"oasisbr": resposta_vufind(registro(autores=(), primary=["JAIME JOSE DE LIMA"], anos=(2008,)))}
        r = self.roda(ref(autores=["Lima, Jaime José"], ano=2008), **respostas)
        self.assertEqual(r["situacao"], "confirmada")
        self.assertEqual(r["diferencas"], [])
        # referência citada também em ordem direta
        r2 = self.roda(ref(autores=["Jaime José de Lima"], ano=2008), **respostas)
        self.assertEqual(r2["situacao"], "confirmada")

    def test_registro_sem_urls_usa_o_id(self):
        dados = registro()
        del dados["urls"]
        r = self.roda(ref(), oasisbr=resposta_vufind(dados))
        self.assertEqual(r["candidato"]["url"], "https://oasisbr.ibict.br/vufind/Record/oai%3Ateste")

    def test_sem_titulo_nao_faz_busca(self):
        chamadas = []

        def contadora(url):
            chamadas.append(url)
            return VAZIO

        confere.baixa_json = contadora
        r = confere.confere_ref({"ref": "SILVA, A. Obra sem título extraído."})
        self.assertEqual(r["situacao"], "nao_verificada")
        self.assertEqual(chamadas, [])

    # ---- utilitários e saída

    def confere_com(self, ref, **respostas):
        original, confere.baixa_json = confere.baixa_json, fake_baixa(**respostas)
        try:
            return confere.confere_ref(ref)
        finally:
            confere.baixa_json = original

    def test_so_o_prenome_igual_nao_e_o_mesmo_autor(self):
        for citado in ("CARVALHO, Mariana", "Mariana Carvalho"):
            r = self.confere_com({"titulo": TITULO, "autores": [citado], "ano": 2012},
                                 oasisbr=resposta_vufind(registro()))
            self.assertEqual(r["situacao"], "divergente", citado)

    def test_sufixo_nao_vale_como_sobrenome(self):
        self.assertEqual(confere.sobrenome("SILVA JÚNIOR, José"), ["silva"])
        self.assertEqual(confere.sobrenome("José da Silva Filho"), ["silva"])

    def test_resenha_de_livro_nao_vira_divergencia(self):
        r = self.confere_com({"titulo": TITULO, "autores": ["FREIRE, Paulo"], "ano": 1987, "tipo": "livro"},
                             oasisbr=resposta_vufind(registro()))
        self.assertEqual(r["situacao"], "nao_encontrada")
        self.assertIsNone(r["candidato"])
        self.assertTrue(any("outra obra" in a and "Ribeiro" in a for a in r["avisos"]))

    def test_doi_nao_conferido_nao_sai_confirmado(self):
        ref = {"titulo": TITULO, "autores": ["RIBEIRO, Mariana"], "ano": 2012, "doi": "10.1234/abc"}
        r = self.confere_com(ref, oasisbr=resposta_vufind(registro()), crossref_doi=(None, "HTTP 503"))
        self.assertEqual(r["situacao"], "nao_verificada")

    def test_iniciais_sem_virgula(self):
        self.assertEqual(confere.sobrenome("BLOND A."), ["blond"])
        self.assertEqual(confere.sobrenome("DAMASCENO V. O. et al."), ["damasceno"])

    def test_registro_com_parte_dos_autores_vira_aviso(self):
        ref = {"titulo": TITULO, "autores": ["OKUMA, S.", "RIBEIRO, M."], "ano": 2012}
        r = self.confere_com(ref, oasisbr=resposta_vufind(registro()))
        self.assertEqual(r["situacao"], "confirmada")
        self.assertTrue(any("parte dos autores" in a for a in r["avisos"]))

    def test_ano_vem_da_pagina_da_revista(self):
        ref = {"titulo": TITULO, "autores": ["RIBEIRO, M."], "ano": 2005, "tipo": "artigo"}
        original, confere.ano_da_pagina = confere.ano_da_pagina, lambda url: 2005
        try:
            r = self.confere_com(ref, oasisbr=resposta_vufind(registro(anos=(2008,))))
        finally:
            confere.ano_da_pagina = original
        self.assertEqual(r["situacao"], "confirmada")
        r = self.confere_com(ref, oasisbr=resposta_vufind(registro(anos=(2008,))))
        self.assertEqual(r["situacao"], "divergente")

    def test_livro_em_outra_edicao(self):
        ref = {"titulo": TITULO, "autores": ["RIBEIRO, M."], "ano": 2001, "tipo": "livro"}
        r = self.confere_com(ref, oasisbr=resposta_vufind(registro(anos=(2017,))))
        self.assertEqual(r["situacao"], "confirmada")
        self.assertTrue(any("outra edição (2017)" in a for a in r["avisos"]))

    def test_titulo_curto_de_outro_autor(self):
        ref = {"titulo": "Prefácio", "autores": ["FOX, K."], "ano": 2012, "tipo": "outro"}
        r = self.confere_com(ref, oasisbr=resposta_vufind(registro(titulo="Prefácio")))
        self.assertEqual(r["situacao"], "nao_encontrada")

    def test_busca_de_novo_com_o_comeco_do_titulo(self):
        longo = TITULO + " do interior de Minas Gerais"
        original = confere.baixa_json

        def baixa(url):
            if "oasisbr" in url and "interior" not in url:
                return resposta_vufind(registro(titulo=longo))
            return fake_baixa()(url)

        confere.baixa_json = baixa
        try:
            r = confere.confere_ref({"titulo": longo, "autores": ["RIBEIRO, M."], "ano": 2012})
        finally:
            confere.baixa_json = original
        self.assertEqual(r["situacao"], "confirmada")

    def test_so_o_titulo_igual_nao_confirma(self):
        ref = {"titulo": TITULO, "autores": ["RIBEIRO, M."], "ano": 2012}
        r = self.confere_com(ref, oasisbr=resposta_vufind(registro(primary=[], anos=())))
        self.assertEqual(r["situacao"], "nao_encontrada")

    def test_normaliza(self):
        self.assertEqual(confere.normaliza("<b>Citações &amp; “Notas”</b>"), "citacoes amp notas")
        self.assertEqual(confere.normaliza("São Miguel — Açú"), "sao miguel acu")

    def test_saida_legivel(self):
        r = self.roda(ref(), oasisbr=resposta_vufind(registro()))
        saida = io.StringIO()
        with redirect_stdout(saida):
            confere.imprime([r], False)
        texto = saida.getvalue()
        self.assertIn("confirmada", texto)
        self.assertIn(URL_REGISTRO, texto)
        self.assertIn("1 referência(s)", texto)


if __name__ == "__main__":
    unittest.main(verbosity=2)
