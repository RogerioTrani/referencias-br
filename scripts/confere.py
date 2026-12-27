#!/usr/bin/env python3
"""Confere referências bibliográficas nas bases brasileiras: Crossref, Oasisbr e BDTD.

Uso: python -X utf8 scripts/confere.py refs.json [--json]

Só biblioteca padrão. O script recebe campos já extraídos (quem lê a ABNT é o agente);
ele apenas busca e compara. Saída: uma linha por referência, ou a lista JSON com --json.
"""

import argparse
import difflib
import json
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

USER_AGENT = "referencias-br/0.1"
TIMEOUT = 25
ESPERA_TENTATIVA = 2
PAUSA_CROSSREF = 1
PARALELAS = 4  # referências ao mesmo tempo, sem pesar nas bases
FILA_CROSSREF = threading.Lock()  # a busca por texto recusa (429) pedidos simultâneos

URL_CROSSREF = "https://api.crossref.org/works"
URL_HANDLES = "https://doi.org/api/handles"
BUSCAS_VUFIND = {
    "oasisbr": "https://oasisbr.ibict.br/vufind/api/v1/search",
    "bdtd": "https://bdtd.ibict.br/vufind/api/v1/search",
}
CAMPOS_VUFIND = ["title", "urls", "publicationDates", "authors", "id", "formats"]
PREPOSICOES = {"de", "da", "do", "das", "dos", "del", "di", "e"}
SUFIXOS = {"junior", "jr", "filho", "neto", "sobrinho"}
ONDE_CONFERIR = {
    "tese": "Catálogo de Teses da CAPES e o repositório da instituição",
    "dissertacao": "Catálogo de Teses da CAPES e o repositório da instituição",
    "livro": "catálogo da editora e Biblioteca Nacional",
    "outro": "catálogo da editora, Biblioteca Nacional ou o site do periódico",
    "artigo": "SciELO, Google Acadêmico ou o site do periódico",
}


# ---------------------------------------------------------------- HTTP

def baixa_json(url):
    """GET JSON. Retorna (dados, None) ou (None, motivo).

    Uma nova tentativa, com espera de 2 s, em erro de rede, 429 ou 5xx.
    """
    motivo = "falha desconhecida"
    for tentativa in (1, 2):
        try:
            pedido = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
            )
            with urllib.request.urlopen(pedido, timeout=TIMEOUT) as resposta:
                texto = resposta.read().decode("utf-8", "replace")
            return json.loads(texto), None
        except urllib.error.HTTPError as erro:
            motivo = f"HTTP {erro.code}"
            if erro.code in (429, 500, 502, 503, 504) and tentativa == 1:
                time.sleep(ESPERA_TENTATIVA)
                continue
            return None, motivo
        except Exception as erro:  # rede, timeout, corpo que não é JSON
            motivo = f"{erro.__class__.__name__}: {erro}"
            if tentativa == 1:
                time.sleep(ESPERA_TENTATIVA)
                continue
    return None, motivo


def ano_da_pagina(url):
    """Ano da edição na página da revista (citation_date), ou None.

    O Oasisbr costuma trazer a data em que o artigo antigo entrou no portal.
    """
    try:
        pedido = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(pedido, timeout=TIMEOUT) as resposta:
            pagina = resposta.read(500_000).decode("utf-8", "replace")
    except Exception:  # é só uma segunda opinião: sem página, fica o ano da base
        return None
    m = re.search(r'name="citation_(?:publication_)?date"\s+content="(\d{4})', pagina)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- normalização

def normaliza(texto):
    """Minúsculas, sem acento, sem pontuação, sem tags HTML, espaços únicos."""
    t = re.sub(r"<[^>]*>", " ", str(texto or ""))
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9]+", " ", t.lower())
    return " ".join(t.split())


def texto_de(valor):
    """Texto simples vindo de campo que pode ser str, lista ou dict."""
    if isinstance(valor, str):
        return valor
    if isinstance(valor, list):
        return " ".join(texto_de(v) for v in valor if v)
    if isinstance(valor, dict):
        return " ".join(texto_de(v) for v in valor.values() if isinstance(v, (str, list)))
    return str(valor or "") if valor else ""


def anos_de(*valores):
    """Anos (1500-2099) encontrados nos valores, ordenados."""
    achados = set()
    for v in valores:
        for m in re.findall(r"\b(?:1[5-9][0-9]{2}|20[0-9]{2})\b", texto_de(v)):
            achados.add(int(m))
    return sorted(achados)


def sobrenome(nome):
    """Palavras do sobrenome: antes da vírgula ("SOUZA, Ana") ou a última ("Ana Souza")."""
    antes, virgula, _ = re.sub(r"\bet\s+al\b\.?", "", str(nome or "")).partition(",")
    palavras = [p for p in normaliza(antes).split() if p not in PREPOSICOES]
    sem_sufixo = [p for p in palavras if p not in SUFIXOS] or palavras
    if virgula:
        return sem_sufixo
    return ([p for p in sem_sufixo if len(p) > 1] or sem_sufixo)[-1:]  # "BLOND A." é Blond


# ---------------------------------------------------------------- comparação

def compara_titulo(t_ref, t_base):
    """'igual' (ratio >= 0,93 ou título + subtítulo), 'parecido' (>= 0,80) ou None."""
    a, b = normaliza(t_ref), normaliza(t_base)
    if not a or not b:
        return None
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    if ratio >= 0.93:
        return "igual"
    menor, maior = sorted((a, b), key=len)
    p_menor, p_maior = menor.split(), maior.split()
    if len(p_menor) >= 4 and p_menor == p_maior[: len(p_menor)]:
        return "igual"
    return "parecido" if ratio >= 0.80 else None


def autor_bate(autores_ref, autores_base):
    """True/False sobre o primeiro autor citado; 'incompleto' ou None se não dá para ver."""
    if not autores_ref or not autores_base:
        return None
    palavras = set()
    for a in autores_base:
        palavras.update(sobrenome(a) if "," in a else normaliza(a).split())
    sob = sobrenome(autores_ref[0])
    if not sob:
        return None
    if any(p in palavras for p in sob):
        return True
    # Registro com menos autores que a citação: vale achar um dos outros citados.
    if len(autores_base) < len(autores_ref) and any(p in palavras for a in autores_ref[1:] for p in sobrenome(a)):
        return "incompleto"
    return False


def ano_bate(ano_ref, anos_base):
    """True, False, 'proximo' (1 ano de diferença, é aviso) ou None."""
    if not ano_ref or not anos_base:
        return None
    if ano_ref in anos_base:
        return True
    if any(abs(ano_ref - a) == 1 for a in anos_base):
        return "proximo"
    return False


# ---------------------------------------------------------------- leitura dos registros

def novo_candidato(base, titulo, autores, anos, url, doi=None):
    return {
        "base": base,
        "titulo": titulo,
        "autores": autores,
        "anos": anos,
        "url": url,
        "doi": doi,
        "via_doi": False,
    }


def autores_vufind(registro):
    """authors.primary/secondary/corporate: podem ser dict, lista ou vazios."""
    saida = []
    autores = registro.get("authors")
    if isinstance(autores, dict):
        grupos = [autores.get(k) for k in ("primary", "secondary", "corporate")]
    elif autores:
        grupos = [autores]
    else:
        grupos = []
    for grupo in grupos:
        itens = grupo.keys() if isinstance(grupo, dict) else (grupo or [])
        for item in itens:
            nome = item if isinstance(item, str) else texto_de(item)
            if nome.strip():
                saida.append(nome.strip())
    return saida


def extrai_vufind(registro, base):
    urls = registro.get("urls")
    url = ""
    for u in urls if isinstance(urls, list) else ([urls] if urls else []):
        url = u.get("url", "") if isinstance(u, dict) else texto_de(u)
        if url:
            break
    id_ = texto_de(registro.get("id"))
    if not url and id_:
        url = BUSCAS_VUFIND[base].split("/vufind")[0] + "/vufind/Record/" + urllib.parse.quote(id_, safe="")
    return novo_candidato(
        base,
        texto_de(registro.get("title")),
        autores_vufind(registro),
        anos_de(registro.get("publicationDates")),
        url,
        doi=id_ if id_.startswith("10.") else None,
    )


def extrai_crossref(item, base):
    titulo = texto_de(item.get("title"))
    subtitulo = texto_de(item.get("subtitle"))
    if subtitulo and normaliza(subtitulo) not in normaliza(titulo):
        titulo = f"{titulo}: {subtitulo}"
    autores = []
    for a in item.get("author") or []:
        if not isinstance(a, dict):
            continue
        nome = ", ".join(x for x in (texto_de(a.get("family")), texto_de(a.get("given"))) if x)
        if nome:
            autores.append(nome)
    doi = texto_de(item.get("DOI")) or None
    url = texto_de(item.get("URL")) or (("https://doi.org/" + doi) if doi else "")
    return novo_candidato(
        base, titulo, autores, anos_de(item.get("issued"), item.get("published")), url, doi
    )


def pontua(titulo, autores, ano, candidato):
    nivel = compara_titulo(titulo, candidato["titulo"])
    a = autor_bate(autores, candidato["autores"])
    n = ano_bate(ano, candidato["anos"])
    pontos = {"igual": 30, "parecido": 10}.get(nivel, 0)
    if a is True:
        pontos += 6
    if n is True:
        pontos += 4
    elif n == "proximo":
        pontos += 2
    if candidato["url"]:
        pontos += 1
    if candidato["doi"]:
        pontos += 1
    if candidato["via_doi"] and nivel == "igual":
        pontos += 3
    return {"nivel": nivel, "autor": a, "ano": n, "pontos": pontos, "candidato": candidato}


# ---------------------------------------------------------------- conferência

def confere_ref(ref):
    ref = ref if isinstance(ref, dict) else {}
    resultado = {
        "ref": texto_de(ref.get("ref")),
        "titulo": texto_de(ref.get("titulo")).strip(),
        "tipo": texto_de(ref.get("tipo")).strip().lower(),
        "doi": texto_de(ref.get("doi")).strip(),
        "situacao": "nao_verificada",
        "candidato": None,
        "diferencas": [],
        "avisos": [],
        "bases": {},
    }
    bases = resultado["bases"]
    titulo = resultado["titulo"]
    if not titulo:
        resultado["avisos"].append('campo "titulo" ausente: nada foi buscado.')
        return resultado

    doi = resultado["doi"]
    autores = [texto_de(a).strip() for a in (ref.get("autores") or []) if texto_de(a).strip()]
    anos_ref = anos_de(ref.get("ano"))
    ano = anos_ref[0] if anos_ref else None
    tipo = resultado["tipo"]
    candidatos = []
    candidato_doi = None

    # 1. DOI na Crossref
    if doi:
        dados, erro = baixa_json(f"{URL_CROSSREF}/{urllib.parse.quote(doi, safe='')}")
        if erro == "HTTP 404":
            bases["crossref-doi"] = "ok"
            hdados, herro = baixa_json(f"{URL_HANDLES}/{urllib.parse.quote(doi, safe='')}")
            if herro == "HTTP 404":  # o handle devolve 404 quando o DOI não existe
                bases["doi.org"] = "ok"
                resultado["diferencas"].append(
                    {"campo": "doi", "citado": doi, "encontrado": "o DOI não resolve"}
                )
            elif herro:
                bases["doi.org"] = f"falhou: {herro}"
                resultado["avisos"].append(
                    f"DOI fora da Crossref e o handle não respondeu ({herro}): não foi possível ver o DOI."
                )
            elif (hdados or {}).get("responseCode") == 1:
                bases["doi.org"] = "ok"
                resultado["avisos"].append(
                    "DOI registrado em outra agência: a Crossref não traz os metadados dele."
                )
            else:
                bases["doi.org"] = "ok"
                resultado["diferencas"].append(
                    {"campo": "doi", "citado": doi, "encontrado": "o DOI não resolve em nenhuma agência"}
                )
        elif erro:
            bases["crossref-doi"] = f"falhou: {erro}"
        else:
            bases["crossref-doi"] = "ok"
            candidato_doi = extrai_crossref((dados or {}).get("message") or {}, "crossref-doi")
            candidato_doi["via_doi"] = True
            candidatos.append(candidato_doi)

    # 2 e 3. Oasisbr e BDTD por título; sem achado, de novo só com o começo dele
    # (as bases exigem todas as palavras, e um erro no subtítulo esconde a obra)
    palavras = normaliza(titulo).split()
    buscas = [titulo] + ([" ".join(palavras[:6])] if len(palavras) > 6 else [])
    for base, url_base in BUSCAS_VUFIND.items():
        for busca in buscas:
            params = [("lookfor", busca), ("type", "Title"), ("limit", "10")]
            params += [("field[]", campo) for campo in CAMPOS_VUFIND]
            dados, erro = baixa_json(f"{url_base}?{urllib.parse.urlencode(params)}")
            if erro:
                bases[base] = f"falhou: {erro}"
                break
            bases[base] = "ok"
            for registro in (dados or {}).get("records") or []:
                if isinstance(registro, dict):
                    candidatos.append(extrai_vufind(registro, base))
            if any(compara_titulo(titulo, c["titulo"]) for c in candidatos):
                break

    # 4. Crossref por texto
    params = [
        ("query.bibliographic", titulo + ((" " + autores[0]) if autores else "")),
        ("rows", "10"),
        ("select", "DOI,title,subtitle,author,issued,container-title,URL"),
    ]
    with FILA_CROSSREF:
        dados, erro = baixa_json(f"{URL_CROSSREF}?{urllib.parse.urlencode(params)}")
        time.sleep(PAUSA_CROSSREF)
    if erro:
        bases["crossref-texto"] = f"falhou: {erro}"
    else:
        bases["crossref-texto"] = "ok"
        for item in ((dados or {}).get("message") or {}).get("items") or []:
            if isinstance(item, dict):
                candidatos.append(extrai_crossref(item, "crossref-texto"))

    # melhor candidato entre todas as bases
    avaliados = [pontua(titulo, autores, ano, c) for c in candidatos]
    com_nivel = [a for a in avaliados if a["nivel"] in ("igual", "parecido")]
    melhor = max(com_nivel, key=lambda a: a["pontos"]) if com_nivel else None

    if doi and candidato_doi is not None:
        if compara_titulo(titulo, candidato_doi["titulo"]) != "igual":
            resultado["diferencas"].append(
                {
                    "campo": "doi",
                    "citado": doi,
                    "encontrado": f"{candidato_doi['titulo']} ({candidato_doi['url']})",
                }
            )

    if melhor and melhor["autor"] and melhor["ano"] is False and tipo != "livro":
        c = melhor["candidato"]
        ano_real = ano_da_pagina(c["url"])
        if ano_real:
            c["anos"] = [ano_real]
            melhor["ano"] = ano_bate(ano, c["anos"])

    # Sem autor que ligue as duas, é outra obra de título igual ou parecido
    # (a resenha de um livro, por exemplo), não a referência citada com erro.
    if (
        melhor
        and not resultado["diferencas"]
        and not melhor["candidato"]["via_doi"]
        and (
            (melhor["autor"] is None and autores and melhor["ano"] is not True)
            or melhor["autor"] is False
            and (
                melhor["nivel"] == "parecido"
                or melhor["ano"] is False
                or tipo == "livro"
                or len(palavras) <= 3
            )
        )
    ):
        c = melhor["candidato"]
        resultado["avisos"].append(
            f"há outra obra de título igual ou parecido: {c['titulo']}, de "
            f"{'; '.join(c['autores']) or 'autor não informado'} ({', '.join(str(a) for a in c['anos']) or 's.d.'}) {c['url']}".rstrip()
        )
        melhor = None

    if melhor:
        c = melhor["candidato"]
        resultado["candidato"] = {
            "base": c["base"],
            "titulo": c["titulo"],
            "autores": c["autores"],
            "ano": c["anos"][0] if c["anos"] else None,
            "url": c["url"],
            "doi": c["doi"],
        }
        if melhor["nivel"] == "parecido":
            resultado["diferencas"].append(
                {"campo": "titulo", "citado": titulo, "encontrado": c["titulo"]}
            )
        else:
            if melhor["autor"] is False:
                resultado["diferencas"].append(
                    {"campo": "autores", "citado": "; ".join(autores), "encontrado": "; ".join(c["autores"])}
                )
            if melhor["ano"] is False and tipo == "livro":
                resultado["avisos"].append(
                    f"a base tem outra edição ({', '.join(str(a) for a in c['anos'])}); a de {ano} não foi conferida."
                )
            elif melhor["ano"] is False:
                resultado["diferencas"].append(
                    {"campo": "ano", "citado": ano, "encontrado": ", ".join(str(a) for a in c["anos"])}
                )
        if not autores:
            resultado["avisos"].append("autores não citados: esse campo não foi conferido.")
        elif melhor["autor"] is None:
            resultado["avisos"].append("o registro encontrado não traz autores: autoria não conferida.")
        elif melhor["autor"] == "incompleto":
            resultado["avisos"].append(
                f"o registro só traz parte dos autores ({'; '.join(c['autores'])}): confira o primeiro."
            )
        if not ano:
            resultado["avisos"].append("ano não citado: esse campo não foi conferido.")
        elif melhor["ano"] == "proximo":
            resultado["avisos"].append(
                f"ano citado {ano} difere 1 ano do registro ({', '.join(str(a) for a in c['anos'])}): confira."
            )
        elif melhor["ano"] is None:
            resultado["avisos"].append("o registro encontrado não traz ano: data não conferida.")
        if not doi:
            resultado["avisos"].append("DOI não citado: esse campo não foi conferido.")

    falhas = [b for b, v in bases.items() if v != "ok"]
    if melhor is None and falhas:
        resultado["situacao"] = "nao_verificada"
    elif melhor is None:
        resultado["situacao"] = "nao_encontrada"
    elif resultado["diferencas"]:
        resultado["situacao"] = "divergente"
    elif doi and any(bases.get(b, "ok") != "ok" for b in ("crossref-doi", "doi.org")) and (
        (melhor["candidato"]["doi"] or "").lower() != doi.lower()
    ):
        resultado["situacao"] = "nao_verificada"
        resultado["avisos"].append("a obra foi achada, mas o DOI citado não pôde ser conferido: repita depois.")
    else:
        resultado["situacao"] = "confirmada"

    if melhor is None:
        resultado["avisos"].append(
            "onde conferir manualmente: " + ONDE_CONFERIR.get(tipo, ONDE_CONFERIR["artigo"])
            + "; não estar nessas bases não significa que a referência seja inventada."
        )
    return resultado


# ---------------------------------------------------------------- saída

def imprime(resultados, saida_json):
    if saida_json:
        print(json.dumps(resultados, ensure_ascii=False, indent=2))
        return
    for i, r in enumerate(resultados, 1):
        linha = f"{i}. [{r['situacao']}] {r['titulo'] or '(sem título)'}"
        c = r["candidato"]
        if c:
            linha += f"  ->  {c['base']}: {c['titulo'][:80]}"
            if c["url"]:
                linha += f"  {c['url']}"
        print(linha)
        for d in r["diferencas"]:
            print(f"   - diferença em {d['campo']}: citado \"{d['citado']}\" / encontrado \"{d['encontrado']}\"")
        for a in r["avisos"]:
            print(f"   - aviso: {a}")
        for b, v in r["bases"].items():
            if v != "ok":
                print(f"   - base {b}: {v}")
    totais = {}
    for r in resultados:
        totais[r["situacao"]] = totais.get(r["situacao"], 0) + 1
    print(f"\n{len(resultados)} referência(s): " + (", ".join(f"{k}: {v}" for k, v in sorted(totais.items())) or "nenhuma"))
    if totais.get("nao_encontrada") or totais.get("nao_verificada"):
        print("Lembrando: ausência de registro não prova que a referência seja falsa. Confira manualmente onde indicado.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Confere referências bibliográficas nas bases brasileiras.")
    parser.add_argument("refs", help="arquivo JSON com a lista de referências")
    parser.add_argument("--json", action="store_true", dest="saida_json", help="imprime a lista JSON")
    args = parser.parse_args(argv)
    with open(args.refs, encoding="utf-8-sig") as f:
        dados = json.load(f)
    if isinstance(dados, dict):
        dados = dados.get("refs") or []
    with ThreadPoolExecutor(max_workers=PARALELAS) as grupo:
        imprime(list(grupo.map(confere_ref, dados)), args.saida_json)
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    sys.exit(main())
