import os

from dotenv import load_dotenv

load_dotenv()

#EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")  # For embedding

INTERVAL_MINUTES = int(os.getenv("CHECK_INTERVAL_MINUTES", "15"))

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-20b")