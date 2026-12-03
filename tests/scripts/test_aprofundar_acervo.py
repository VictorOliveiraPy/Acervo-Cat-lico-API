"""Regras do aprofundamento: o que reescrever, o que aceitar e como juntar ao verbete."""

from __future__ import annotations

from scripts.aprofundar_acervo import conferir_aprofundado, mesclar, precisa_aprofundar

ORIGINAL = {
    "id": "doutrina-social:bem-comum",
    "slug": "bem-comum",
    "titulo": "Bem Comum",
    "categoria": "doutrina-social",
    "resumo": "O conjunto das condições da vida social.",
    "corpo": "Texto curto. " * 40,
    "tags": ["sociedade"],
    "imagem": "https://upload.wikimedia.org/x.jpg",
    "imagem_credito": None,
    "ordem": 2,
    "fontes": ["Catecismo da Igreja Católica, n. 1906"],
}

CORPO_LONGO = " ".join(["palavra"] * 450)
NOVO = {
    "corpo": CORPO_LONGO,
    "fontes": ["Catecismo da Igreja Católica, nn. 1905-1912", "Compêndio da Doutrina Social da Igreja, nn. 164-170"],
    "faq": [{"pergunta": "O que é o bem comum?", "resposta": "É o conjunto das condições..."}],
}


def test_only_short_entries_need_more() -> None:
    assert precisa_aprofundar(ORIGINAL, minimo=200)
    assert not precisa_aprofundar({**ORIGINAL, "corpo": CORPO_LONGO}, minimo=200)


def test_accepts_a_longer_sourced_text() -> None:
    assert conferir_aprofundado(ORIGINAL, NOVO) == []


def test_refuses_short_unsourced_or_bloated_text() -> None:
    assert any("palavras" in e for e in conferir_aprofundado(ORIGINAL, {**NOVO, "corpo": "curto demais"}))
    assert any("palavras" in e for e in conferir_aprofundado(ORIGINAL, {**NOVO, "corpo": " ".join(["x"] * 1500)}))
    assert any("fontes" in e for e in conferir_aprofundado(ORIGINAL, {**NOVO, "fontes": []}))


def test_refuses_changing_the_address_of_the_entry() -> None:
    # id, slug, título e categoria são URLs indexadas: o aprofundamento não toca neles.
    for campo in ("id", "slug", "titulo", "categoria"):
        erros = conferir_aprofundado(ORIGINAL, {**NOVO, campo: "outro"})
        assert any(campo in e for e in erros), campo


def test_refuses_unknown_fields_and_bad_faq() -> None:
    assert any("campo" in e for e in conferir_aprofundado(ORIGINAL, {**NOVO, "imagem": "https://x"}))
    assert any("faq" in e for e in conferir_aprofundado(ORIGINAL, {**NOVO, "faq": [{"pergunta": "?"}]}))


def test_merge_keeps_everything_else_and_old_sources_first() -> None:
    junto = mesclar(ORIGINAL, NOVO)
    assert junto["corpo"] == CORPO_LONGO
    assert junto["imagem"] == ORIGINAL["imagem"] and junto["ordem"] == 2 and junto["tags"] == ["sociedade"]
    assert junto["fontes"] == [
        "Catecismo da Igreja Católica, n. 1906",
        "Catecismo da Igreja Católica, nn. 1905-1912",
        "Compêndio da Doutrina Social da Igreja, nn. 164-170",
    ]
    assert junto["faq"] == NOVO["faq"]
    assert mesclar(ORIGINAL, {**NOVO, "fontes": ["Catecismo da Igreja Católica, n. 1906"]})["fontes"] == ORIGINAL["fontes"]


def test_merge_keeps_an_existing_faq_when_none_comes() -> None:
    com_faq = {**ORIGINAL, "faq": [{"pergunta": "A?", "resposta": "B"}]}
    sem = {k: v for k, v in NOVO.items() if k != "faq"}
    assert mesclar(com_faq, sem)["faq"] == com_faq["faq"]
