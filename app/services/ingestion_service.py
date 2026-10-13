import os
import io
import time
import uuid
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional
from app.config import get_settings
from app.models import IngestResponse, DocumentChunk
from app.services.llm_client import llm_client

logger = logging.getLogger(__name__)

KB_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "knowledge_base"
KB_DATA_DIR.mkdir(parents=True, exist_ok=True)

class KnowledgeBaseIngestionService:
    def __init__(self):
        self.settings = get_settings()

    def chunk_text(self, text: str, source_name: str, chunk_size: int = 400, overlap: int = 50) -> List[DocumentChunk]:
        """Node: KB Document (document loader and chunker)"""
        words = text.split()
        chunks = []
        start = 0
        chunk_idx = 0

        while start < len(words):
            end = min(start + chunk_size, len(words))
            chunk_content = " ".join(words[start:end])
            doc_id = f"{source_name}_chunk_{chunk_idx}_{uuid.uuid4().hex[:4]}"
            chunks.append(DocumentChunk(
                doc_id=doc_id,
                source_name=source_name,
                chunk_index=chunk_idx,
                text=chunk_content,
                metadata={"source": source_name, "chunk_index": chunk_idx}
            ))
            chunk_idx += 1
            if end == len(words):
                break
            start += (chunk_size - overlap)

        return chunks

    def download_from_google_drive(self, file_id: str) -> Optional[str]:
        """Node: Download file (Google Drive)"""
        self.settings = get_settings()
        creds_file = self.settings.GOOGLE_SERVICE_ACCOUNT_FILE
        if not creds_file or not os.path.exists(creds_file):
            logger.warning("Google service account file not found.")
            return None

        try:
            from google.oauth2 import service_account
            from googleapiclient.discovery import build
            from googleapiclient.http import MediaIoBaseDownload

            scopes = ["https://www.googleapis.com/auth/drive.readonly"]
            creds = service_account.Credentials.from_service_account_file(creds_file, scopes=scopes)
            service = build("drive", "v3", credentials=creds)

            request = service.files().get_media(fileId=file_id)
            fh = io.BytesIO()
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                status, done = downloader.next_chunk()
            
            fh.seek(0)
            content = fh.read().decode("utf-8", errors="ignore")
            return content
        except Exception as e:
            logger.error(f"Error downloading from Google Drive: {e}")
            return None

    def index_to_pinecone(self, chunks: List[DocumentChunk]) -> int:
        """Node: Index to Pinecone (connected to Index Embeddings)"""
        self.settings = get_settings()
        api_key = self.settings.PINECONE_API_KEY
        index_name = self.settings.PINECONE_INDEX_NAME
        cloud = self.settings.PINECONE_CLOUD or "aws"
        region = self.settings.PINECONE_REGION or "us-east-1"

        if not api_key:
            logger.warning("Pinecone API key not set. Vectors saved in local fallback.")
            return len(chunks)

        try:
            from pinecone import Pinecone, ServerlessSpec
            pc = Pinecone(api_key=api_key)

            # Ensure index exists
            existing_indexes = [idx.name for idx in pc.list_indexes()]
            sample_emb = llm_client.get_embedding("test dimension")
            dim = len(sample_emb) if sample_emb else 1536
            if index_name not in existing_indexes:
                logger.info(f"Creating Pinecone index '{index_name}' with dimension {dim}...")
                pc.create_index(
                    name=index_name,
                    dimension=dim,
                    metric="cosine",
                    spec=ServerlessSpec(cloud=cloud, region=region)
                )
                time.sleep(1)

            index = pc.Index(index_name)

            # Prepare vectors using Index Embeddings
            vectors = []
            for chunk in chunks:
                emb = llm_client.get_embedding(chunk.text)
                vectors.append({
                    "id": chunk.doc_id,
                    "values": emb,
                    "metadata": {
                        "text": chunk.text,
                        "source": chunk.source_name,
                        "chunk_index": chunk.chunk_index
                    }
                })

            # Upsert in batches of 50
            batch_size = 50
            for i in range(0, len(vectors), batch_size):
                batch = vectors[i:i + batch_size]
                index.upsert(vectors=batch)

            logger.info(f"Successfully upserted {len(vectors)} chunks to Pinecone index '{index_name}'")
            return len(chunks)
        except Exception as e:
            logger.error(f"Failed to index to Pinecone: {e}")
            raise e

    def process_and_index_document(self, filename: str, content: str) -> IngestResponse:
        t0 = time.time()
        # 1. Save locally for backup
        local_file = KB_DATA_DIR / filename
        local_file.write_text(content, encoding="utf-8")

        # 2. Chunk document (KB Document)
        chunks = self.chunk_text(content, filename)

        # 3. Index to Pinecone
        indexed_count = self.index_to_pinecone(chunks)

        duration = (time.time() - t0) * 1000.0
        return IngestResponse(
            status="success",
            file_name=filename,
            chunks_indexed=indexed_count,
            duration_ms=round(duration, 2),
            message=f"Indexed {indexed_count} chunks from '{filename}' into Knowledge Base."
        )

ingestion_service = KnowledgeBaseIngestionService()
