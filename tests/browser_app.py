"""Isolated browser fixture. Never imported by the deployed application."""
import os
import tempfile

import numpy as np

storage = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = storage.name
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["HF_HUB_OFFLINE"] = "1"

from app.main import app
from app import generation, rag


def completion(question, hits, key):
    yield hits[0]["text"]
    yield " [1]"


generation.installed = lambda key: key == generation.DEFAULT
generation.completion = completion
rag.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32) / 2


@app.get("/test/fixture")
def fixture():
    return {"fixture": "docshare-browser"}
