"""Тесты парсера документов."""

from infrastructure.knowledge.document_parser import chunk_text, parse_file


def test_chunk_text_splits_paragraphs():
    text = "Первый абзац.\n\nВторой абзац с большим количеством текста для проверки."
    chunks = chunk_text(text, base_metadata={"source": "test"})
    assert len(chunks) >= 1
    assert chunks[0]["metadata"]["source"] == "test"


def test_parse_txt_file(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("Строка один\nСтрока два", encoding="utf-8")
    text, meta = parse_file(path)
    assert "Строка один" in text
    assert meta["source_type"] == "text"


def test_docx_keeps_body_order_and_empty_table_cells(tmp_path):
    from docx import Document

    doc = Document()
    doc.add_paragraph("До таблицы")
    table = doc.add_table(rows=1, cols=3)
    table.cell(0, 0).text = "A"
    table.cell(0, 2).text = "C"
    doc.add_paragraph("После таблицы")
    path = tmp_path / "ordered.docx"
    doc.save(path)
    text, _ = parse_file(path)
    assert text.index("До таблицы") < text.index("A |  | C") < text.index("После таблицы")


def test_tabular_parser_exposes_coverage(tmp_path):
    from infrastructure.knowledge.document_parser import parse_dataset_rows

    path = tmp_path / "data.csv"
    path.write_text("a\n1\n2\n3\n", encoding="utf-8")
    _, meta = parse_dataset_rows(path, max_rows=2)
    assert meta["rows"] == 3
    assert meta["included_rows"] == 2
    assert meta["rows_truncated"] is True
