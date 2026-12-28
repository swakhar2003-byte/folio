import pymupdf as fitz
import pytest


@pytest.fixture
def make_pdf(tmp_path):
    def create(name: str, labels: list[str]) -> tuple:
        path = tmp_path / name
        document = fitz.open()
        for label in labels:
            page = document.new_page(width=300, height=400)
            page.insert_text((40, 60), label, fontsize=18)
        document.save(path)
        document.close()
        return path

    return create
