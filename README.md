# referencias-br

Skill para agentes de código (Claude Code e compatíveis com `SKILL.md`) que confere se as referências de uma bibliografia existem, procurando em bases usadas no Brasil: Crossref, Oasisbr e BDTD. Sem chave de acesso, só com a biblioteca padrão do Python 3.10+.

## Instalar no Claude Code

```
git clone https://github.com/RogerioTrani/referencias-br ~/.claude/skills/referencias-br
```

Depois, peça: "confira a bibliografia deste arquivo".

## Usar só o script

```
python -X utf8 scripts/confere.py refs.json
```

O formato de `refs.json` está no [SKILL.md](SKILL.md).

## O que o resultado quer dizer

| Situação | Significado |
|---|---|
| `confirmada` | a obra existe com esses dados; leia os avisos |
| `divergente` | a obra existe, mas autor, ano, título ou DOI não batem |
| `nao_encontrada` | não está nessas três bases |
| `nao_verificada` | uma base não respondeu; repita depois |

**Não encontrada não significa inventada.** Livros, sites, relatórios e revistas pequenas costumam ficar fora dessas bases. Num teste com 170 referências reais, 71 não foram encontradas e pediram conferência manual.

A skill confere se a obra existe, não se ela diz o que o texto afirma. Uma bibliografia de 170 itens leva cerca de 13 minutos.

## Testes

```
python -X utf8 scripts/test_confere.py
```
