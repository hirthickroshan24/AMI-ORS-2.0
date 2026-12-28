"""Run the full pytest suite with temporary storage and mocked integrations."""

import os
import sys
import tempfile
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.chdir(root)
    with tempfile.TemporaryDirectory(prefix="ami-pytest-") as tmp:
        os.environ.update({
            "SQLITE_DB_PATH": str(Path(tmp) / "test.db"),
            "AMI_SQLITE_OVERRIDE": str(Path(tmp) / "test.db"),
            "OFFLINE_MOCK_MODE": "True",
            "EMAIL_MODE": "mock",
            "PINECONE_API_KEY": "",
            "GEMINI_API_KEY": "",
            "GOOGLE_SHEET_ID": "",
            "GOOGLE_DRIVE_FOLDER_ID": "",
        })
        # Prevent the application dotenv loader from overriding test settings.
        import dotenv

        dotenv.load_dotenv = lambda *args, **kwargs: False
        import pytest

        return pytest.main(sys.argv[1:] or ["-q"])


if __name__ == "__main__":
    raise SystemExit(main())
