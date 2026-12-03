"""Aprofunda os verbetes curtos do acervo com fontes oficiais da Igreja, pelo Claude Code.

Usa o comando `claude -p` da máquina (a assinatura do Claude Code), sem chave de API.
Cada verbete com corpo curto vira um pedido: o Claude confere o tema no vatican.va
(Catecismo, Compêndio da Doutrina Social, documentos do Magistério) e na Bíblia,
reescreve o corpo com 400 a 650 palavras, lista as fontes e acrescenta perguntas
frequentes. `id`, `slug`, título, categoria, imagem e o resto ficam como estão.

    # Teste: os 3 primeiros verbetes curtos, sem gravar no acervo:
    python -m scripts.aprofundar_acervo --categorias doutrina-social --limite 3 --teste

    # Aprofunda as categorias (só os verbetes com menos de 200 palavras):
    python -m scripts.aprofundar_acervo --categorias doutrina-social mandamentos

Pode parar e rodar de novo: cada verbete pronto fica em `.aprofundamento/pecas/` até a
categoria ser gravada. As traduções desses verbetes ficam desatualizadas: rode o
`scripts.traduzir_acervo --refazer` depois, nas categorias aprofundadas.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.models import Dataset

RAIZ = Path(__file__).resolve().parents[1]
DADOS = RAIZ / "app" / "data"
TRABALHO = RAIZ / ".aprofundamento"
MODELOS = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
CAMPOS_NOVOS = {"corpo", "fontes", "faq"}
FIXOS = ("id", "slug", "titulo", "categoria")
MIN_PALAVRAS, MAX_PALAVRAS = 330, 900

# Só sites oficiais da Santa Sé e a Bíblia: é deles que o acervo tira a doutrina.
FONTES_PERMITIDAS = [
    "WebFetch(domain:www.vatican.va)",
    "WebFetch(domain:vatican.va)",
    "WebFetch(domain:www.vaticannews.va)",
    "WebFetch(domain:press.vatican.va)",
    "WebFetch(domain:www.cnbb.org.br)",
    "WebSearch",
]

INSTRUCOES = """Você aprofunda verbetes do Compêndio Católico, uma enciclopédia católica em português do Brasil.

Recebe um verbete em JSON (curto demais) e devolve SÓ um objeto JSON, sem cercas de código:
{"corpo": "...", "fontes": ["..."], "faq": [{"pergunta": "...", "resposta": "..."}]}

Como escrever o corpo:
- De 400 a 650 palavras, em 3 a 6 parágrafos separados por uma linha em branco (\\n\\n).
- Tom de enciclopédia catequética: claro, fiel ao Magistério, sem opinião pessoal e sem sermão.
- Explique o que é, de onde vem (Escritura e Tradição), o que a Igreja ensina e por quê, e o que isso significa na vida do fiel.
- Mantenha os fatos certos do texto atual; corrija o que estiver errado segundo as fontes.

Fontes (obrigatório):
- Confira cada afirmação doutrinária no vatican.va com WebFetch: o Catecismo em português
  (https://www.vatican.va/archive/cathechism_po/index_new/prima-pagina-cic_po.html), o Compêndio
  da Doutrina Social da Igreja, o Código de Direito Canônico, encíclicas, exortações e
  documentos conciliares. Use a Bíblia para citar a Escritura.
- Só cite número de parágrafo, cânon ou documento que você conferiu na fonte. Não invente citação;
  citação literal só curta e exata. Onde a Igreja deixa a questão em aberto, diga isso.
- "fontes": de 2 a 6 referências em texto, no formato "Catecismo da Igreja Católica, nn. 1905-1912"
  ou "Papa Leão XIII, encíclica Rerum novarum (1891), n. 20".

Perguntas frequentes:
- "faq": 2 ou 3 perguntas que as pessoas realmente buscam sobre o tema, com respostas de 1 a 3 frases.

Não mude id, slug, título nem categoria. Não acrescente nenhum outro campo."""


def palavras(texto: str) -> int:
    return len(texto.split())


def precisa_aprofundar(item: dict[str, Any], minimo: int) -> bool:
    return palavras(str(item.get("corpo", ""))) < minimo


def conferir_aprofundado(original: dict[str, Any], novo: dict[str, Any]) -> list[str]:
    """O que impede de aceitar o texto novo; lista vazia quando está bom."""
    erros = []
    for campo in FIXOS:
        if campo in novo and novo[campo] != original.get(campo):
            erros.append(f"{campo} mudou")
    extras = set(novo) - CAMPOS_NOVOS - set(FIXOS)
    if extras:
        erros.append(f"campo inesperado: {', '.join(sorted(extras))}")
    corpo = str(novo.get("corpo", ""))
    n = palavras(corpo)
    if not MIN_PALAVRAS <= n <= MAX_PALAVRAS:
        erros.append(f"corpo com {n} palavras (esperado {MIN_PALAVRAS} a {MAX_PALAVRAS})")
    fontes = novo.get("fontes")
    if not isinstance(fontes, list) or not fontes or not all(isinstance(f, str) and f.strip() for f in fontes):
        erros.append("fontes ausentes")
    faq = novo.get("faq", [])
    if not isinstance(faq, list) or not all(
        isinstance(p, dict) and str(p.get("pergunta", "")).strip() and str(p.get("resposta", "")).strip()
        for p in faq
    ):
        erros.append("faq fora do formato")
    return erros


def mesclar(original: dict[str, Any], novo: dict[str, Any]) -> dict[str, Any]:
    """O verbete com o corpo novo; fontes antigas primeiro, sem repetir; o resto intacto."""
    fontes = list(original.get("fontes") or [])
    fontes += [f for f in novo.get("fontes", []) if f not in fontes]
    junto = {**original, "corpo": novo["corpo"], "fontes": fontes}
    if novo.get("faq"):
        junto["faq"] = novo["faq"]
    return junto


def ler(caminho: Path) -> dict[str, Any]:
    return json.loads(caminho.read_text(encoding="utf-8"))


def sem_cercas(texto: str) -> str:
    texto = texto.strip()
    if texto.startswith("```"):
        texto = texto.split("\n", 1)[1].rsplit("```", 1)[0]
    inicio, fim = texto.find("{"), texto.rfind("}")
    return texto[inicio : fim + 1] if inicio >= 0 else texto


class LimiteDeUso(RuntimeError):
    """A assinatura chegou ao limite: parar tudo e tentar mais tarde."""


def perguntar_ao_claude(item: dict[str, Any], modelo: str) -> str:
    claude = shutil.which("claude")
    if claude is None:
        raise SystemExit("O comando `claude` (Claude Code) não está instalado nesta máquina.")
    processo = subprocess.run(  # noqa: S603
        [
            claude, "-p", "--model", modelo, "--effort", "medium",
            "--tools", "WebFetch,WebSearch",
            "--allowedTools", *FONTES_PERMITIDAS,
            "--no-session-persistence", "--output-format", "json",
            "--system-prompt", INSTRUCOES,
        ],
        input=json.dumps(item, ensure_ascii=False, indent=2),
        capture_output=True,
        text=True,
        # Fora do repositório: o CLAUDE.md do projeto não entra no pedido.
        cwd=tempfile.gettempdir(),
        timeout=1500,
    )
    try:
        saida = json.loads(processo.stdout)
    except json.JSONDecodeError as erro:
        texto = (processo.stdout + processo.stderr).strip()
        if "limit" in texto.lower():
            raise LimiteDeUso(texto[:200]) from erro
        raise RuntimeError(f"saída inesperada do claude: {texto[:200]}") from erro
    if saida.get("is_error"):
        texto = str(saida.get("result", ""))
        if "limit" in texto.lower():
            raise LimiteDeUso(texto[:200])
        raise RuntimeError(texto[:200])
    return str(saida["result"])


def aprofundar_verbete(item: dict[str, Any], guardado: Path, modelo: str) -> dict[str, Any]:
    if guardado.exists():
        return ler(guardado)
    problema = ""
    for _ in range(2):
        try:
            novo = json.loads(sem_cercas(perguntar_ao_claude(item, modelo)))
        except json.JSONDecodeError:
            problema = "resposta não é JSON"
            continue
        erros = conferir_aprofundado(item, novo)
        if not erros:
            junto = mesclar(item, novo)
            guardado.parent.mkdir(parents=True, exist_ok=True)
            guardado.write_text(json.dumps(junto, ensure_ascii=False), encoding="utf-8")
            return junto
        problema = "; ".join(erros)
    raise ValueError(problema)


def aprofundar_categoria(
    categoria: str, minimo: int, limite: int | None, paralelo: int, modelo: str, teste: bool
) -> tuple[int, list[str]]:
    caminho = DADOS / f"{categoria}.json"
    dados = ler(caminho)
    alvos = [i for i, item in enumerate(dados["itens"]) if precisa_aprofundar(item, minimo)]
    if limite:
        alvos = alvos[:limite]
    pecas = TRABALHO / "pecas" / categoria

    def um(indice: int) -> tuple[int, dict[str, Any] | str]:
        item = dados["itens"][indice]
        try:
            return indice, aprofundar_verbete(item, pecas / f"{item['slug']}.json", modelo)
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as erro:
            return indice, f"{categoria}/{item['slug']}: {erro}"

    with ThreadPoolExecutor(max_workers=paralelo) as executor:
        resultados = dict(executor.map(um, alvos))

    falhas = [r for r in resultados.values() if isinstance(r, str)]
    prontos = {i: r for i, r in resultados.items() if isinstance(r, dict)}
    # Grava o que ficou bom; os que falharam continuam curtos e entram na próxima rodada.
    for indice, novo in prontos.items():
        dados["itens"][indice] = novo
    try:
        Dataset.model_validate(dados)
    except ValidationError as erro:
        return 0, [*falhas, f"{categoria}: não passa no modelo ({erro.error_count()} erros)"]
    destino = TRABALHO / "teste" / f"{categoria}.json" if teste else caminho
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(json.dumps(dados, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if not teste:
        for novo in prontos.values():
            (pecas / f"{novo['slug']}.json").unlink(missing_ok=True)
    return len(prontos), falhas


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--categorias", nargs="+", required=True)
    parser.add_argument("--minimo", type=int, default=200, help="aprofunda corpo com menos palavras (padrão: 200)")
    parser.add_argument("--limite", type=int, help="no máximo N verbetes por categoria")
    parser.add_argument("--paralelo", type=int, default=3)
    parser.add_argument("--modelo", choices=sorted(MODELOS), default="sonnet")
    parser.add_argument("--teste", action="store_true", help="grava em .aprofundamento/teste/, não no acervo")
    args = parser.parse_args()

    total, todas_falhas = 0, []
    for categoria in args.categorias:
        if not (DADOS / f"{categoria}.json").exists():
            raise SystemExit(f"Categoria desconhecida: {categoria}")
        try:
            feitos, falhas = aprofundar_categoria(
                categoria, args.minimo, args.limite, args.paralelo, MODELOS[args.modelo], args.teste
            )
        except LimiteDeUso as erro:
            print(f"Limite de uso da assinatura: {erro}. Rode de novo mais tarde.", flush=True)
            sys.exit(2)
        total += feitos
        todas_falhas += falhas
        print(f"{categoria}: {feitos} aprofundados, {len(falhas)} falhas", flush=True)
    for falha in todas_falhas:
        print(f"  falhou: {falha}", flush=True)
    print(f"Total: {total} verbetes aprofundados.", flush=True)


if __name__ == "__main__":
    main()
