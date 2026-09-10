"""使用 PyMuPDF 从 PDF 抽取文本或按页渲染图像（供多模态 LLM 使用）。"""
import base64
import fitz  # PyMuPDF


def extract_text(pdf_path, max_pages=None):
    """按页抽取纯文本，返回 [{'page': int, 'text': str}, ...]。"""
    doc = fitz.open(pdf_path)
    try:
        n = doc.page_count if max_pages is None else min(doc.page_count, max_pages)
        pages = []
        for i in range(n):
            pages.append({"page": i + 1, "text": doc[i].get_text("text")})
        return pages
    finally:
        doc.close()


def render_page_images(pdf_path, dpi=150, max_pages=None):
    """把每页渲染为 PNG 并转 base64，返回 [{'page': int, 'b64': str}, ...]。"""
    doc = fitz.open(pdf_path)
    try:
        n = doc.page_count if max_pages is None else min(doc.page_count, max_pages)
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        images = []
        for i in range(n):
            pix = doc[i].get_pixmap(matrix=mat)
            png = pix.tobytes("png")
            images.append({"page": i + 1, "b64": base64.b64encode(png).decode("ascii")})
        return images
    finally:
        doc.close()
