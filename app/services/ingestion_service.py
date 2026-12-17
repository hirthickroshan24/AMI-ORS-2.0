import io
import logging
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
    """Secure document ingestion: validates filenames, extracts PDF/text content, chunks, and indexes."""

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
    def extract_text_from_bytes(filename: str, content_bytes: bytes) -> str:
        """Extracts plain text from real PDFs (%PDF header) or UTF-8 text documents."""
        ext = Path(filename).suffix.lower()
        if ext == ".pdf" and content_bytes.lstrip().startswith(b"%PDF"):
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content_bytes))
            pages_text = []
            for page in reader.pages:
                extracted = page.extract_text() or ""
                if extracted.strip():
                    pages_text.append(extracted.strip())
            text = "\n\n".join(pages_text)
            if not text.strip():
                raise ValueError("PDF contains no extractable text.")
            return text

        return content_bytes.decode("utf-8", errors="ignore")

    @staticmethod
    def extract_text_from_path(file_path: Path) -> str:
        """Reads and extracts text from a local KB file (PDF or text)."""
        if file_path.suffix.lower() == ".pdf":
            return KnowledgeBaseIngestionService.extract_text_from_bytes(
                file_path.name, file_path.read_bytes()
            )
        return file_path.read_text(encoding="utf-8", errors="ignore")

    def chunk_text(
        self, text: str, source_name: str, chunk_size: int = 250, overlap: int = 40
    ) -> List[DocumentChunk]:
        """Splits document text into overlapping word chunks for retrieval."""
        words = text.split()
        chunks: List[DocumentChunk] = []
        start = 0
        chunk_idx = 0

        while start < len(words):
            end = min(start + chunk_size, len(words))
            chunk_content = " ".join(words[start:end])
            doc_id = f"{source_name}_chunk_{chunk_idx}_{uuid.uuid4().hex[:6]}"
            chunks.append(
                DocumentChunk(
                    doc_id=doc_id,
                    source_name=source_name,
                    chunk_index=chunk_idx,
                    text=chunk_content,
                    metadata={"source": source_name, "chunk_index": chunk_idx},
                )
            )
            chunk_idx += 1
            if end == len(words):
                break
            start += max(chunk_size - overlap, 1)

        return chunks

    def download_from_google_drive(self, file_id: str) -> Optional[bytes]:
        """Downloads raw bytes of a file from Google Drive using Service Account credentials."""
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
        """Indexes chunks into Pinecone if configured, otherwise reports local KB availability."""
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
                vectors.append(
                    {
                        "id": chunk.doc_id,
                        "values": emb,
                        "metadata": {
                            "text": chunk.text,
                            "source": chunk.source_name,
                            "chunk_index": chunk.chunk_index,
                        },
                    }
                )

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
        text = self.extract_text_from_bytes(safe_name, content_bytes)

        kb_dir = target_dir or self.kb_dir
        kb_dir.mkdir(parents=True, exist_ok=True)
        local_file = kb_dir / safe_name
        local_file.write_bytes(content_bytes)

        chunks = self.chunk_text(text, safe_name)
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
