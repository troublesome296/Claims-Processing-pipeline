import os

ENABLE_EVAL_HOOK = os.getenv("ENABLE_EVAL_HOOK", "true").lower() in ("1", "true", "yes")
SOAP_URL = os.getenv("SOAP_URL", "https://d1zpa9eaxy19y4.cloudfront.net/core")
SOAP_USER = os.getenv("SOAP_USER", "sandbox")
SOAP_PASS = os.getenv("SOAP_PASS", "starr-sandbox")

# LLM / VLM configuration: "ollama" (local), "openai", "gemini", or "heuristic" (offline fallback)
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "heuristic").lower()
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5vl:7b")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

DB_PATH = os.getenv("DB_PATH", "starr_claims.db")
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads")
