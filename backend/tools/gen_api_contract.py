"""Regenerate docs/API_CONTRACT.md:  cd backend; ..\\.venv\\Scripts\\python.exe -m tools.gen_api_contract"""

from tools.api_contract import DOC_PATH, write_document

if __name__ == "__main__":
    text = write_document()
    print(f"wrote {DOC_PATH} ({len(text.splitlines())} lines)")
