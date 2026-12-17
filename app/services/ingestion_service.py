import io
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from app.config import BASE_DIR, get_settings
from app.models import DocumentChunk, IngestResponse
from app.services.llm_client import llm_client

logger = logging.getLogger(__name__)

KB_DATA_DIR = BASE_DIR / "data" / "knowledge_base"
KB_DATA_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_KB_EXTENSIONS = {".txt", ".md", ".pdf", ".csv", ".json"}


class KnowledgeBaseIngestionService:
    """Secure document ingestion: validates filenames, extracts PDF/text pages & sections, chunks, and indexes."""

    def __init__(self):
        self.settings = get_settings()
        self.kb_dir = KB_DATA_DIR

    @staticmethod
    def sanitize_filename(filename: str) -> str:
        """Prevents path traversal by extracting basename and enforcing allowed extensions."""
        cleaned = Path(filename or "").name.strip()
        if not cleaned or cleaned in {".", ".."}:
            raise ValueError("Invalid filename provided.")
        ext = Path(cleaned).suffix.lower()
        if ext not in ALLOWED_KB_EXTENSIONS:
            raise ValueError(
                f"Unsupported file type '{ext}'. Allowed types: {', '.join(sorted(ALLOWED_KB_EXTENSIONS))}"
            )
        return cleaned

    @staticmethod
    def extract_pages_from_bytes(filename: str, content_bytes: bytes) -> List[Dict[str, Any]]:
        """Extracts page-aware text from real PDFs (%PDF header) or plain text documents."""
        ext = Path(filename).suffix.lower()
        if ext == ".pdf" and content_bytes.lstrip().startswith(b"%PDF"):
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content_bytes))
            pages: List[Dict[str, Any]] = []
            for idx, page in enumerate(reader.pages, start=1):
                extracted = (page.extract_text() or "").strip()
                if extracted:
                    pages.append({"page": idx, "text": extracted})
            if not pages:
                raise ValueError("PDF contains no extractable text.")
            return pages

        decoded = content_bytes.decode("utf-8", errors="ignore")
        return [{"page": None, "text": decoded}]

    @staticmethod
    def extract_text_from_bytes(filename: str, content_bytes: bytes) -> str:
        pages = KnowledgeBaseIngestionService.extract_pages_from_bytes(filename, content_bytes)
        return "\n\n".join(p["text"] for p in pages)

    @staticmethod
    def extract_pages_from_path(file_path: Path) -> List[Dict[str, Any]]:
        return KnowledgeBaseIngestionService.extract_pages_from_bytes(
            file_path.name, file_path.read_bytes()
        )

    @staticmethod
    def extract_text_from_path(file_path: Path) -> str:
        pages = KnowledgeBaseIngestionService.extract_pages_from_path(file_path)
        return "\n\n".join(p["text"] for p in pages)

    @staticmethod
    def _detect_section_header(line: str) -> Optional[str]:
        stripped = line.strip()
        if not stripped or len(stripped) > 90:
            return None
        if re.match(r"^#{1,3}\s+\S+", stripped):
            return stripped.lstrip("#").strip()
        if re.match(r"^\d{1,2}\.\s+[A-Z][A-Za-z0-9 /&()-]{2,65}$", stripped):
            return stripped
        return None

    def chunk_pages(
        self,
        pages: List[Dict[str, Any]],
        source_name: str,
        chunk_size: int = 160,
        overlap: int = 25,
    ) -> List[DocumentChunk]:
        """Splits page-aware text into chunks while preserving page numbers and section headings."""
        chunks: List[DocumentChunk] = []
        chunk_idx = 0

        for page_obj in pages:
            page_num = page_obj.get("page")
            raw_text = page_obj.get("text", "")
            lines = raw_text.splitlines()

            current_section: Optional[str] = None
            section_blocks: List[Dict[str, Any]] = []
            buffer_lines: List[str] = []

            for line in lines:
                hdr = self._detect_section_header(line)
                if hdr:
                    if buffer_lines:
                        section_blocks.append({"section": current_section, "text": "\n".join(buffer_lines)})
                        buffer_lines = []
                    current_section = hdr
                buffer_lines.append(line)

            if buffer_lines:
                section_blocks.append({"section": current_section, "text": "\n".join(buffer_lines)})

            for block in section_blocks:
                words = block["text"].split()
                if not words:
                    continue
                start = 0
                while start < len(words):
                    end = min(start + chunk_size, len(words))
                    chunk_content = " ".join(words[start:end])
                    doc_id = f"{source_name}_chunk_{chunk_idx}_{uuid.uuid4().hex[:6]}"
                    meta: Dict[str, Any] = {
                        "source": source_name,
                        "chunk_index": chunk_idx,
                    }
                    if page_num is not None:
                        meta["page"] = page_num
                    if block["section"]:
                        meta["section"] = block["section"]

                    chunks.append(
                        DocumentChunk(
                            doc_id=doc_id,
                            source_name=source_name,
                            chunk_index=chunk_idx,
                            text=chunk_content,
                            metadata=meta,
                        )
                    )
                    chunk_idx += 1
                    if end == len(words):
                        break
                    start += max(chunk_size - overlap, 1)

        return chunks

    def chunk_text(
        self, text: str, source_name: str, chunk_size: int = 250, overlap: int = 40
    ) -> List[DocumentChunk]:
        return self.chunk_pages(
            pages=[{"page": None, "text": text}],
            source_name=source_name,
            chunk_size=chunk_size,
            overlap=overlap,
        )

    def download_from_google_drive(self, file_id: str) -> Optional[bytes]:
        self.settings = get_settings()
        creds_path = self.settings.resolve_path(self.settings.GOOGLE_SERVICE_ACCOUNT_FILE)
        if not creds_path.exists():
            logger.warning("Google service account file not found.")
            return None

        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
            from googleapiclient.http import MediaIoBaseDownload

            scopes = ["https://www.googleapis.com/auth/drive.readonly"]
            creds = service_account.Credentials.from_service_account_file(str(creds_path), scopes=scopes)
            service = build("drive", "v3", credentials=creds)

            request = service.files().get_media(fileId=file_id)
            fh = io.BytesIO()
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()

            fh.seek(0)
            return fh.read()
        except Exception as e:
            logger.error(f"Error downloading from Google Drive: {e}")
            return None

    def index_to_pinecone(self, chunks: List[DocumentChunk]) -> Dict[str, Any]:
        self.settings = get_settings()
        api_key = self.settings.PINECONE_API_KEY
        index_name = self.settings.PINECONE_INDEX_NAME
        cloud = self.settings.PINECONE_CLOUD or "aws"
        region = self.settings.PINECONE_REGION or "us-east-1"

        if not api_key or self.settings.OFFLINE_MOCK_MODE:
            return {"mode": "local", "count": len(chunks)}

        try:
            from pinecone import Pinecone, ServerlessSpec

            pc = Pinecone(api_key=api_key)
            existing_indexes = [idx.name for idx in pc.list_indexes()]
            sample_emb = llm_client.get_embedding("dimension check", dimension=1024)
            dim = len(sample_emb)

            if index_name not in existing_indexes:
                logger.info(f"Creating Pinecone index '{index_name}' with dimension {dim}...")
                pc.create_index(
                    name=index_name,
                    dimension=dim,
                    metric="cosine",
                    spec=ServerlessSpec(cloud=cloud, region=region),
                )
                time.sleep(1)

            index = pc.Index(index_name)
            vectors = []
            for chunk in chunks:
                emb = llm_client.get_embedding(chunk.text, dimension=dim)
                md = {
                    "text": chunk.text,
                    "source": chunk.source_name,
                    "chunk_index": chunk.chunk_index,
                }
                if "page" in chunk.metadata:
                    md["page"] = chunk.metadata["page"]
                if "section" in chunk.metadata:
                    md["section"] = chunk.metadata["section"]
                vectors.append({"id": chunk.doc_id, "values": emb, "metadata": md})

            batch_size = 50
            for i in range(0, len(vectors), batch_size):
                index.upsert(vectors=vectors[i : i + batch_size])

            return {"mode": "pinecone", "count": len(chunks)}
        except Exception as e:
            logger.warning(f"Pinecone indexing failed ({e}); keeping chunks saved locally.")
            return {"mode": "local_fallback", "count": len(chunks), "error": str(e)}

    def process_and_index_bytes(
        self, filename: str, content_bytes: bytes, target_dir: Optional[Path] = None
    ) -> IngestResponse:
        t0 = time.time()
        safe_name = self.sanitize_filename(filename)
        pages = self.extract_pages_from_bytes(safe_name, content_bytes)

        kb_dir = target_dir or self.kb_dir
        kb_dir.mkdir(parents=True, exist_ok=True)
        local_file = kb_dir / safe_name
        local_file.write_bytes(content_bytes)

        chunks = self.chunk_pages(pages, safe_name)
        index_res = self.index_to_pinecone(chunks)

        duration = (time.time() - t0) * 1000.0
        mode_label = (
            "Pinecone vector store"
            if index_res["mode"] == "pinecone"
            else "local knowledge base (Pinecone unavailable/offline)"
        )
        return IngestResponse(
            status="success",
            file_name=safe_name,
            chunks_indexed=index_res["count"],
            duration_ms=round(duration, 2),
            message=f"Indexed {index_res['count']} chunks from '{safe_name}' into {mode_label}.",
        )

    def process_and_index_document(
        self, filename: str, content: str, target_dir: Optional[Path] = None
    ) -> IngestResponse:
        return self.process_and_index_bytes(
            filename=filename,
            content_bytes=content.encode("utf-8"),
            target_dir=target_dir,
        )

    def list_kb_files(self, target_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
        kb_dir = target_dir or self.kb_dir
        kb_dir.mkdir(parents=True, exist_ok=True)
        files = []
        for f in sorted(kb_dir.iterdir()):
            if f.is_file() and f.suffix.lower() in ALLOWED_KB_EXTENSIONS:
                files.append(
                    {
                        "name": f.name,
                        "extension": f.suffix.lower(),
                        "size_bytes": f.stat().st_size,
                    }
                )
        return files


ingestion_service = KnowledgeBaseIngestionService()
