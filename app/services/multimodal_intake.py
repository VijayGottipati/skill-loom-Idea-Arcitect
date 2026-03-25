import asyncio
import base64
import json
from io import BytesIO
from typing import Any

import fitz  # PyMuPDF
from PIL import Image

from app.config import settings
from app.schemas.context_object import ContextObject


CONTEXT_EXTRACTION_PROMPT = """You are the Librarian for The Architect's Council.
Analyze the attached content (image or document) and produce a single JSON object for downstream R&D agents.

The JSON must include these keys exactly:
- "title": string
- "summary": string
- "key_points": array of strings
- "entities": array of strings (names, products, orgs)
- "technical_terms": array of strings
- "suggested_questions": array of strings (open questions for the council)
- "raw_extraction_notes": string or null (uncertainty, OCR issues, missing text)
- "source_mime": string
- "page_count": number or null

Be precise; if something is illegible, say so in raw_extraction_notes.
"""


class MultimodalIntakeError(RuntimeError):
    pass


class MultimodalIntake:
    """Parse PDFs and images into a Context_Object via Ollama (llava), OpenAI, or Gemini."""

    def __init__(self) -> None:
        self._gemini_key = settings.gemini_api_key
        self._openai_key = settings.openai_api_key

    def _use_ollama_vision(self) -> bool:
        return settings.llm_provider.strip().lower() == "ollama"

    async def parse_bytes(self, data: bytes, mime: str) -> ContextObject:
        m = (mime or "").lower().split(";")[0].strip()
        if m == "application/pdf":
            return await asyncio.to_thread(self._parse_pdf_sync, data)
        if m.startswith("image/"):
            return await asyncio.to_thread(self._parse_image_sync, data, m)
        raise MultimodalIntakeError(f"Unsupported MIME type: {mime}")

    def _parse_image_sync(self, data: bytes, mime: str) -> ContextObject:
        mime_jpeg, jpeg_bytes = downscale_image_if_large(data)
        if self._use_ollama_vision():
            return self._ollama_image(jpeg_bytes, mime_jpeg or mime)
        if self._openai_key:
            return self._openai_vision_images([(mime_jpeg, jpeg_bytes)], mime, page_count=None)
        if self._gemini_key:
            return self._gemini_image(jpeg_bytes, mime_jpeg or mime)
        raise MultimodalIntakeError(
            "Multimodal intake: set LLM_PROVIDER=ollama and pull a vision model (OLLAMA_VISION_MODEL, e.g. llava), "
            "or set OPENAI_API_KEY, or GEMINI_API_KEY with LLM_PROVIDER=gemini."
        )

    def _parse_pdf_sync(self, data: bytes) -> ContextObject:
        if self._use_ollama_vision():
            return self._ollama_pdf_as_page_images(data)
        if self._openai_key:
            return self._openai_pdf_as_page_images(data)
        if self._gemini_key:
            return self._gemini_multipart(
                [{"mime_type": "application/pdf", "data": data}],
                "application/pdf",
                page_count=self._pdf_page_count(data),
            )
        raise MultimodalIntakeError(
            "Multimodal intake: set LLM_PROVIDER=ollama + vision model, or OPENAI_API_KEY, or GEMINI_API_KEY."
        )

    @staticmethod
    def _pdf_page_count(data: bytes) -> int:
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            return len(doc)
        finally:
            doc.close()

    def _ollama_image(self, data: bytes, mime: str) -> ContextObject:
        from app.services.ollama_chat import bytes_images_to_b64, ollama_vision_json_sync

        b64_list = bytes_images_to_b64([(mime, data)])
        obj = ollama_vision_json_sync(
            settings.ollama_base_url,
            settings.ollama_vision_model,
            CONTEXT_EXTRACTION_PROMPT,
            b64_list,
        )
        return self._coerce_context(json.dumps(obj), mime, None)

    def _ollama_pdf_as_page_images(self, data: bytes) -> ContextObject:
        max_pages = 8
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            n = len(doc)
            images: list[tuple[str, bytes]] = []
            for i in range(min(n, max_pages)):
                page = doc.load_page(i)
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                img_bytes = pix.tobytes("png")
                images.append(("image/png", img_bytes))
        finally:
            doc.close()

        from app.services.ollama_chat import bytes_images_to_b64, ollama_vision_json_sync

        b64_list = bytes_images_to_b64(images)
        obj = ollama_vision_json_sync(
            settings.ollama_base_url,
            settings.ollama_vision_model,
            CONTEXT_EXTRACTION_PROMPT,
            b64_list,
            timeout_sec=600.0,
        )
        return self._coerce_context(json.dumps(obj), "application/pdf", n)

    def _gemini_image(self, data: bytes, mime: str) -> ContextObject:
        import google.generativeai as genai

        genai.configure(api_key=self._gemini_key)
        model = genai.GenerativeModel(settings.vision_model_gemini)
        im = Image.open(BytesIO(data))
        generation_config = genai.GenerationConfig(
            response_mime_type="application/json",
            temperature=0.2,
        )
        resp = model.generate_content(
            [im, CONTEXT_EXTRACTION_PROMPT],
            generation_config=generation_config,
        )
        text = (resp.text or "").strip()
        return self._coerce_context(text, mime, None)

    def _gemini_multipart(
        self,
        parts: list[dict[str, Any]],
        source_mime: str,
        page_count: int | None,
    ) -> ContextObject:
        import google.generativeai as genai

        genai.configure(api_key=self._gemini_key)
        model = genai.GenerativeModel(settings.vision_model_gemini)
        content: list[Any] = []
        for p in parts:
            content.append({"mime_type": p["mime_type"], "data": p["data"]})
        content.append(CONTEXT_EXTRACTION_PROMPT)

        generation_config = genai.GenerationConfig(
            response_mime_type="application/json",
            temperature=0.2,
        )
        resp = model.generate_content(content, generation_config=generation_config)
        text = (resp.text or "").strip()
        return self._coerce_context(text, source_mime, page_count)

    def _openai_vision_images(
        self,
        images: list[tuple[str, bytes]],
        source_mime: str,
        page_count: int | None,
    ) -> ContextObject:
        from openai import OpenAI

        client = OpenAI(api_key=self._openai_key)
        user_content: list[dict[str, Any]] = [{"type": "text", "text": CONTEXT_EXTRACTION_PROMPT}]
        for im_mime, raw in images:
            b64 = base64.standard_b64encode(raw).decode("ascii")
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{im_mime};base64,{b64}"},
                }
            )

        completion = client.chat.completions.create(
            model=settings.vision_model_openai,
            temperature=0.2,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": "You output only valid JSON matching the user instructions.",
                },
                {"role": "user", "content": user_content},
            ],
        )
        text = (completion.choices[0].message.content or "").strip()
        return self._coerce_context(text, source_mime, page_count)

    def _openai_pdf_as_page_images(self, data: bytes) -> ContextObject:
        max_pages = 8
        doc = fitz.open(stream=data, filetype="pdf")
        try:
            n = len(doc)
            images: list[tuple[str, bytes]] = []
            for i in range(min(n, max_pages)):
                page = doc.load_page(i)
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                img_bytes = pix.tobytes("png")
                images.append(("image/png", img_bytes))
        finally:
            doc.close()

        return self._openai_vision_images(images, "application/pdf", page_count=n)

    @staticmethod
    def _coerce_context(raw_json: str, source_mime: str, page_count: int | None) -> ContextObject:
        try:
            obj = json.loads(raw_json)
        except json.JSONDecodeError as e:
            raise MultimodalIntakeError(f"Vision model returned non-JSON: {e}") from e
        if not isinstance(obj, dict):
            raise MultimodalIntakeError("Vision model JSON root must be an object.")
        obj.setdefault("source_mime", source_mime)
        if page_count is not None:
            obj.setdefault("page_count", page_count)
        return ContextObject.model_validate(obj)


def downscale_image_if_large(data: bytes, max_side: int = 2048) -> tuple[str, bytes]:
    """Return (mime, bytes) possibly resized JPEG for cheaper vision calls."""
    im = Image.open(BytesIO(data))
    im = im.convert("RGB")
    w, h = im.size
    if max(w, h) <= max_side:
        buf = BytesIO()
        im.save(buf, format="JPEG", quality=88)
        return "image/jpeg", buf.getvalue()
    scale = max_side / float(max(w, h))
    im = im.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return "image/jpeg", buf.getvalue()
