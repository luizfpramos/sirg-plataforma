"""Tabela com texto e células mescladas (2.25).

A disposição fica em `Quadro.layout`:

  mesclas   [{"l": chave da linha, "c": chave da coluna, "nl": linhas, "nc": colunas}] — a célula do canto de cima,
            à esquerda, e quantas linhas e colunas ela cobre. A coluna "" é a dos rótulos (a primeira da tabela).
  larguras  {chave da coluna: % da largura da tabela} — vazio, a tabela divide o espaço sozinha.
  limites   {chave da coluna: caracteres} — máximo de cada célula de texto da coluna (cabe no espaço da página).
  rotulos   título da coluna dos rótulos, no cabeçalho (vazio: fica em branco, como antes).

As mesclas apontam para as chaves, não para posições: mudar a ordem das linhas não quebra a gravação. Na hora de
desenhar, a mescla que não cabe mais (linha apagada, outra mescla por cima) é ignorada, e as células voltam a aparecer.
Só a célula do canto guarda o valor; as cobertas não são preenchidas nem contam como "a preencher".
"""
ROTULO = ""                 # chave da coluna dos rótulos
MAXIMO_MESCLAS = 200
MAXIMO_LIMITE = 5000


class Invalido(Exception):
    pass


def chaves(calc, q):
    """(chaves das linhas, chaves das colunas com a dos rótulos na frente), na ordem da tabela."""
    return [li.chave for li in calc.linhas_de(q)], [ROTULO] + [c.chave for c in calc.colunas_de(q)]


def _int(v, nome):
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise Invalido(f"Valor inválido para {nome}.")
    return n


def normalizar(layout, chaves_l, chaves_c):
    """Confere a disposição vinda da tela. Recusa mescla fora da tabela, de uma célula só ou sobreposta a outra."""
    layout = layout or {}
    if not isinstance(layout, dict):
        raise Invalido("Disposição da tabela inválida.")
    mesclas = layout.get("mesclas") or []
    if not isinstance(mesclas, list) or len(mesclas) > MAXIMO_MESCLAS:
        raise Invalido("Lista de células mescladas inválida.")
    ocupadas, out = set(), []
    for m in mesclas:
        if not isinstance(m, dict) or m.get("l") not in chaves_l or m.get("c") not in chaves_c:
            raise Invalido("Uma das células mescladas não está na tabela.")
        i, j = chaves_l.index(m["l"]), chaves_c.index(m["c"])
        nl, nc = _int(m.get("nl", 1), "linhas"), _int(m.get("nc", 1), "colunas")
        if nl < 1 or nc < 1 or nl * nc < 2:
            raise Invalido("Para mesclar, escolha pelo menos duas células.")
        if i + nl > len(chaves_l) or j + nc > len(chaves_c):
            raise Invalido("A mesclagem passa da borda da tabela.")
        celulas = {(a, b) for a in range(i, i + nl) for b in range(j, j + nc)}
        if celulas & ocupadas:
            raise Invalido("Duas mesclagens não podem cobrir a mesma célula.")
        ocupadas |= celulas
        out.append({"l": m["l"], "c": m["c"], "nl": nl, "nc": nc})
    larguras = {}
    for k, v in (layout.get("larguras") or {}).items():
        if v in (None, ""):
            continue
        if k not in chaves_c:
            raise Invalido("Largura de uma coluna que não está na tabela.")
        try:
            w = round(float(v), 1)
        except (TypeError, ValueError):
            raise Invalido("A largura de cada coluna é um número (% da tabela).")
        if not 2 <= w <= 95:
            raise Invalido("A largura de cada coluna vai de 2% a 95% da tabela.")
        larguras[k] = w
    if larguras and len(larguras) == len(chaves_c) and sum(larguras.values()) > 100.5:
        raise Invalido("As larguras das colunas somam mais de 100%.")
    limites = {}
    for k, v in (layout.get("limites") or {}).items():
        if v in (None, ""):
            continue
        if k not in chaves_c or k == ROTULO:
            raise Invalido("Limite de uma coluna que não está na tabela.")
        n = _int(v, "o limite de caracteres")
        if not 1 <= n <= MAXIMO_LIMITE:
            raise Invalido(f"O limite de caracteres vai de 1 a {MAXIMO_LIMITE}.")
        limites[k] = n
    rotulos = str(layout.get("rotulos") or "").strip()[:120]
    return {k: v for k, v in (("mesclas", out), ("larguras", larguras), ("limites", limites), ("rotulos", rotulos)) if v}


def mapa(layout, chaves_l, chaves_c):
    """({(i, j): (nl, nc)} das células de canto, {(i, j)} das cobertas), nas posições da tabela desenhada.
    Mesclas que não cabem (linha ou coluna fora da tabela, sobrepostas) ficam de fora, sem erro."""
    ancoras, cobertas, ocupadas = {}, set(), set()
    for m in (layout or {}).get("mesclas") or []:
        try:
            i, j = chaves_l.index(m.get("l")), chaves_c.index(m.get("c"))
            nl = min(int(m.get("nl", 1)), len(chaves_l) - i)
            nc = min(int(m.get("nc", 1)), len(chaves_c) - j)
        except (ValueError, TypeError):
            continue
        celulas = {(a, b) for a in range(i, i + nl) for b in range(j, j + nc)}
        if nl * nc < 2 or celulas & ocupadas:
            continue
        ocupadas |= celulas
        ancoras[(i, j)] = (nl, nc)
        cobertas |= celulas - {(i, j)}
    return ancoras, cobertas


def cobertas(calc, q):
    """{(chave da linha, chave da coluna)} das células cobertas por uma mescla (não se preenchem)."""
    if not (q.layout or {}).get("mesclas"):
        return set()
    ls, cs = chaves(calc, q)
    _, cob = mapa(q.layout, ls, cs)
    return {(ls[i], cs[j]) for i, j in cob}


def coberta(linha, coluna):
    """True se a célula (Linha, Coluna) está coberta por uma mescla do quadro (fora da célula do canto)."""
    q = linha.quadro
    if not (q.layout or {}).get("mesclas"):
        return False
    ls = list(q.linhas.order_by("ordem", "id").values_list("chave", flat=True))
    cs = [ROTULO] + list(q.colunas.order_by("ordem", "id").values_list("chave", flat=True))
    _, cob = mapa(q.layout, ls, cs)
    return any(ls[i] == linha.chave and cs[j] == coluna.chave for i, j in cob)


def larguras(layout, chaves_c):
    """Larguras em % para cada coluna desenhada, ou None. As que faltam dividem o que sobra."""
    dadas = {k: v for k, v in ((layout or {}).get("larguras") or {}).items() if k in chaves_c}
    if not dadas:
        return None
    livres = [k for k in chaves_c if k not in dadas]
    sobra = max(0.0, 100.0 - sum(dadas.values()))
    cada = round(sobra / len(livres), 1) if livres else 0
    out = [dadas.get(k, cada) for k in chaves_c]
    total = sum(out) or 1
    return [round(w * 100 / total, 2) for w in out]


def limite(layout, chave_coluna):
    return ((layout or {}).get("limites") or {}).get(chave_coluna)
