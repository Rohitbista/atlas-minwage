import os

from dotenv import load_dotenv

load_dotenv()

#EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")  # For embedding

INTERVAL_MINUTES = int(os.getenv("CHECK_INTERVAL_MINUTES", "15"))